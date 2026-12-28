"""Synthetic contract tests for the Blackwell admission controller.

No GPU, no network, no real host keys: every piece of evidence is synthetic.
Security checks must hold under python -O (no assert-dependent logic in the
module under test).
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import blackwell_admission as ba

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3
CAP = 28 * GIB
GPU_UUID = "GPU-1a2b3c4d-5e6f-4a1b-9c2d-3e4f5a6b7c8d"
OTHER_UUID = "GPU-ffffffff-0000-4000-8000-000000000001"
PCI = "00000000:41:00.0"
GPU_NAME = "NVIDIA RTX PRO 6000 Blackwell Workstation Edition"
HOST_KEY = b"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIsynthetic-forever-home-host-key"
OTHER_KEY = b"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIsynthetic-impostor-host-key"
SECRET_MARKER = "hf_SYNTHETICSECRETTOKEN0123456789"
TOTAL_LAYERS = 29
PID = 424242
T0 = 1_798_300_000.0
HOLD_IF = "if: " + "$" + "{{ false }}"


def _sign(key: bytes, nonce: str) -> bytes:
    return hmac.new(key, nonce.encode(), hashlib.sha256).digest()


def fake_signature_verifier(public_key: bytes, nonce: str, signature: bytes) -> bool:
    return hmac.compare_digest(signature, _sign(public_key, nonce))


def fake_attestation_verifier(report: bytes, nonce: str, gpu_uuid: str) -> bool:
    return hmac.compare_digest(report, _sign(b"nvidia-root", nonce + gpu_uuid))


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class World:
    """One synthetic forever-home with a pinned GPU and model."""

    def __init__(self, tmp_path: Path) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.tmp = tmp_path
        self.model_bytes = b"GGUF" + bytes(range(256)) * 64
        self.model_path = tmp_path / "models" / "synthetic.gguf"
        self.model_path.parent.mkdir()
        self.model_path.write_bytes(self.model_bytes)
        self.weights_sha = hashlib.sha256(self.model_bytes).hexdigest()
        self.manifest_sha = hashlib.sha256(b"synthetic-manifest-revision").hexdigest()
        self.lease_dir = tmp_path / "leases"
        self.lease_dir.mkdir()
        self.clock = Clock()
        self.policy_raw = {
            "schema": ba.POLICY_SCHEMA,
            "host": {"host_key_sha256_fingerprints": [hashlib.sha256(HOST_KEY).hexdigest()]},
            "gpus": [{"uuid": GPU_UUID, "pci_bus_id": PCI}],
            "model": {
                "label": "SZL-Qwen2.5-7B-Instruct-Q4_K_M",
                "weights_sha256": self.weights_sha,
                "manifest_sha256": self.manifest_sha,
                "size_bytes": len(self.model_bytes),
                "total_layers": TOTAL_LAYERS,
            },
            "lease_ttl_seconds": 60,
            "max_measurement_age_seconds": 30,
            "max_attestation_age_seconds": 300,
            "vram_cap_bytes": CAP,
        }
        self.host_key = HOST_KEY
        self.host_source = "host_key_signature"
        self.sign_with = HOST_KEY
        self.nonce_override = None
        self.gpu = ba.GpuIdentityEvidence(source="nvml", uuid=GPU_UUID, pci_bus_id=PCI, name=GPU_NAME)
        self.attestation_mode = None  # None | "fresh" | "stale" | "bad_nonce" | "bad_report"
        self.n_gpu_layers = TOTAL_LAYERS
        self.offloaded_layers = TOTAL_LAYERS
        self.vram = 9 * GIB
        self.process_pid = PID
        self.process_uuid = GPU_UUID
        self.measured_offset = 0.0
        self.measured_at_override = "unset"
        self.events = []
        self.generated = False
        self.on_generate = None
        self.on_load = None
        self.manifest_observed = self.manifest_sha

    # -- callbacks --------------------------------------------------------
    def collect_identity(self, nonce: str) -> ba.IdentityBundle:
        echoed = self.nonce_override if self.nonce_override is not None else nonce
        host = ba.HostIdentityEvidence(
            source=self.host_source,
            public_key=self.host_key,
            nonce=echoed,
            signature=_sign(self.sign_with, nonce),
        )
        att = None
        if self.attestation_mode is not None:
            issued = self.clock() - (1000 if self.attestation_mode == "stale" else 5)
            att_nonce = "0" * 64 if self.attestation_mode == "bad_nonce" else nonce
            report = (
                b"forged"
                if self.attestation_mode == "bad_report"
                else _sign(b"nvidia-root", nonce + GPU_UUID)
            )
            att = ba.AttestationEvidence(nonce=att_nonce, gpu_uuid=GPU_UUID, issued_at=issued, report=report)
        return ba.IdentityBundle(host=host, gpu=self.gpu, attestation=att)

    def load_model(self, path, *, n_gpu_layers):
        self.events.append(("load", n_gpu_layers))
        if self.on_load:
            self.on_load()
        return {"handle": "synthetic"}

    def collect_residency(self, handle) -> ba.ResidencyEvidence:
        measured = self.clock() - self.measured_offset
        if self.measured_at_override != "unset":
            measured = self.measured_at_override
        return ba.ResidencyEvidence(
            gpu_uuid=GPU_UUID,
            pid=PID,
            n_gpu_layers=self.n_gpu_layers,
            offloaded_layers=self.offloaded_layers,
            total_layers=TOTAL_LAYERS,
            processes=(ba.ComputeProcess(pid=self.process_pid, gpu_uuid=self.process_uuid, used_memory_bytes=self.vram),),
            measured_at=measured,
        )

    def generate(self, handle):
        if self.on_generate:
            self.on_generate()
        self.generated = True
        return {"review": "synthetic-output"}

    def unload(self, handle):
        self.events.append(("unload",))

    # -- construction -----------------------------------------------------
    def controller(self, **kw) -> ba.BlackwellAdmissionController:
        policy = ba.parse_policy(self.policy_raw)
        leases = ba.LeaseManager(self.lease_dir, ttl_seconds=policy.lease_ttl_seconds, clock=self.clock)
        verifier = kw.pop("host_signature_verifier", fake_signature_verifier)
        if verifier is not None:
            # Synthetic fake verifiers are injected, so they must opt in explicitly.
            kw.setdefault("allow_unreviewed_host_verifier", True)
        return ba.BlackwellAdmissionController(
            policy,
            lease_manager=leases,
            host_signature_verifier=verifier,
            attestation_verifier=kw.pop("attestation_verifier", fake_attestation_verifier),
            clock=self.clock,
            **kw,
        )

    def request(self, **overrides) -> ba.RunRequest:
        base = dict(
            run_id="run-20261226-001",
            owner="kamay-ouroboros-review",
            collect_identity=self.collect_identity,
            load_model=self.load_model,
            collect_residency=self.collect_residency,
            generate=self.generate,
            model_path=self.model_path,
            observed_manifest_sha256=self.manifest_observed,
            expected_pid=PID,
            unload=self.unload,
            receipt_path=self.tmp / "receipt.json",
        )
        base.update(overrides)
        return ba.RunRequest(**base)

    def run(self, **overrides) -> ba.AdmissionResult:
        return self.controller().run(self.request(**overrides))

    def lease_manager(self) -> ba.LeaseManager:
        return ba.LeaseManager(self.lease_dir, ttl_seconds=60, clock=self.clock)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "world")


def assert_refused(result: ba.AdmissionResult, code: str, world: World) -> dict:
    if result.decision != ba.REFUSE:
        raise AssertionError(f"expected REFUSE {code}, got {result.decision}")
    assert result.exit_code == ba.EXIT_REFUSE
    assert result.exit_code != 0
    assert result.reason_code == code
    assert result.output is None
    receipt = result.receipt
    assert receipt["decision"] == ba.REFUSE
    assert receipt["admitted"] is False
    assert receipt["reason_code"] == code
    assert receipt["reason_code"] in ba.REASON_CODES
    assert receipt["authority"] == "NONE"
    on_disk = json.loads((world.tmp / "receipt.json").read_text())
    assert on_disk == receipt
    # Lease always released: no record left and the lock is free.
    assert not list(world.lease_dir.glob("*.lease.json"))
    _assert_lock_free(world.lease_dir, GPU_UUID)
    return receipt


def _assert_lock_free(lease_dir: Path, uuid: str) -> None:
    lock = lease_dir / f"{uuid}.lock"
    if not lock.exists():
        return
    fd = os.open(str(lock), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ------------------------------------------------------------------ positive
def test_full_synthetic_positive_path_admits_with_complete_receipt(world):
    result = world.run()
    assert result.decision == ba.ADMIT
    assert result.exit_code == 0
    assert result.reason_code is None
    assert result.output == {"review": "synthetic-output"}
    r = result.receipt
    assert r["admitted"] is True and r["reason_code"] is None and r["stage"] is None
    assert all(r["checks"][c] == ba.PASS for c in ba.CHECK_ORDER if c != "attestation")
    assert r["checks"]["attestation"] == ba.NOT_RUN
    f = r["facts"]
    assert f["attestation"] == "NOT_RUN"
    assert f["identity_level"] == "PINNED_HOST_KEY_UUID_PCI_MINIMUM"
    assert f["host_key_sha256_fingerprint"] == hashlib.sha256(HOST_KEY).hexdigest()
    assert f["gpu_uuid"] == GPU_UUID and f["pci_bus_id"] == PCI
    assert re.fullmatch(r"lease-[0-9a-f]{32}", f["lease_id"])
    assert f["model_sha256"] == world.weights_sha
    assert f["manifest_sha256"] == world.manifest_sha
    assert f["model_size_bytes"] == len(world.model_bytes)
    assert f["model_lane"] == "local_gguf"
    assert f["n_gpu_layers"] == f["total_layers"] == TOTAL_LAYERS
    assert f["vram_used_bytes"] == 9 * GIB
    assert f["vram_cap_bytes"] == 30064771072
    assert f["vram_measured_at"].endswith("Z") and f["lease_expires_at"].endswith("Z")
    assert r["run_id"] == "run-20261226-001"
    assert r["live_review_hold"] is True
    assert json.loads((world.tmp / "receipt.json").read_text()) == r
    assert ("load", TOTAL_LAYERS) in world.events and ("unload",) in world.events
    assert not list(world.lease_dir.glob("*.lease.json"))
    _assert_lock_free(world.lease_dir, GPU_UUID)


def test_positive_path_with_fresh_attestation_labels_attested_identity(world):
    world.attestation_mode = "fresh"
    result = world.run()
    assert result.decision == ba.ADMIT
    assert result.receipt["facts"]["attestation"] == "VERIFIED"
    assert result.receipt["facts"]["identity_level"] == "PINNED_HOST_KEY_UUID_PCI_PLUS_DEVICE_ATTESTATION"
    assert result.receipt["checks"]["attestation"] == ba.PASS


def test_exactly_28_gib_passes(world):
    world.vram = CAP
    result = world.run()
    assert result.decision == ba.ADMIT
    assert result.receipt["facts"]["vram_used_bytes"] == 28 * 1024**3


def test_endpoint_lane_with_proven_digest_admits(world):
    served = {"sha256": world.weights_sha, "manifest_sha256": world.manifest_sha, "size_bytes": len(world.model_bytes)}
    result = world.run(model_path=None, endpoint_evidence=served)
    assert result.decision == ba.ADMIT
    assert result.receipt["facts"]["model_lane"] == "endpoint"


# ------------------------------------------------------------------ fixed codes
def test_reason_codes_are_exactly_the_seven_fixed_codes():
    assert ba.REASON_CODES == (
        "HOST_IDENTITY_UNVERIFIED",
        "LEASE_UNAVAILABLE",
        "LEASE_EXPIRED",
        "MODEL_DIGEST_MISMATCH",
        "GPU_RESIDENCY_UNPROVEN",
        "VRAM_CAP_EXCEEDED",
        "ATTESTATION_STALE",
    )
    assert set(ba.REASON_DETAIL) == set(ba.REASON_CODES)
    assert ba.AdmissionRefused("SOMETHING_ELSE").code == "HOST_IDENTITY_UNVERIFIED"


def test_every_fixed_code_is_reachable(tmp_path):
    seen = set()
    counter = [0]

    def fresh():
        counter[0] += 1
        return World(tmp_path / f"s{counter[0]}")

    def scenario(mutate):
        w = fresh()
        mutate(w)
        return w.run().reason_code

    seen.add(scenario(lambda w: setattr(w, "host_key", OTHER_KEY)))
    seen.add(scenario(lambda w: setattr(w, "attestation_mode", "stale")))
    seen.add(scenario(lambda w: setattr(w, "vram", CAP + 1)))
    seen.add(scenario(lambda w: setattr(w, "n_gpu_layers", 0)))
    seen.add(scenario(lambda w: setattr(w, "manifest_observed", "0" * 64)))

    w = fresh()
    held = w.lease_manager().acquire(gpu_uuid=GPU_UUID, owner="other", run_id="other-run", model_sha256=w.weights_sha)
    seen.add(w.run().reason_code)
    held.release()

    w = fresh()
    w.on_generate = lambda: setattr(w.clock, "t", w.clock.t + 3600)
    seen.add(w.run().reason_code)
    assert seen == set(ba.REASON_CODES)


# ------------------------------------------------------------------ 1. identity
def test_unpinned_host_key_refused(world):
    world.host_key = OTHER_KEY
    world.sign_with = OTHER_KEY
    r = assert_refused(world.run(), "HOST_IDENTITY_UNVERIFIED", world)
    assert r["checks"]["host_identity"] == ba.FAIL
    assert r["checks"]["lease"] == ba.NOT_RUN
    assert world.events == [] and world.generated is False


def test_bad_signature_refused(world):
    world.sign_with = OTHER_KEY
    assert_refused(world.run(), "HOST_IDENTITY_UNVERIFIED", world)


def test_replayed_nonce_refused(world):
    world.nonce_override = "a" * 64
    assert_refused(world.run(), "HOST_IDENTITY_UNVERIFIED", world)


def test_missing_signature_verifier_refused(world):
    result = world.controller(host_signature_verifier=None).run(world.request())
    assert_refused(result, "HOST_IDENTITY_UNVERIFIED", world)


def test_verifier_returning_truthy_non_true_refused(world):
    result = world.controller(host_signature_verifier=lambda *a: 1).run(world.request())
    assert_refused(result, "HOST_IDENTITY_UNVERIFIED", world)


def test_verifier_exception_refused(world):
    def boom(*a):
        raise RuntimeError("verifier exploded at /secret/path")

    r = assert_refused(world.controller(host_signature_verifier=boom).run(world.request()), "HOST_IDENTITY_UNVERIFIED", world)
    assert "/secret/path" not in json.dumps(r)


@pytest.mark.parametrize("source", ["env", "environment", "flag", "hostname", "runner_label", "cuda_visible_devices"])
def test_bypass_host_sources_refused(world, source):
    world.host_source = source
    assert_refused(world.run(), "HOST_IDENTITY_UNVERIFIED", world)


@pytest.mark.parametrize(
    "gpu",
    [
        ba.GpuIdentityEvidence(source="cuda_visible_devices", uuid=GPU_UUID, pci_bus_id=PCI, name=GPU_NAME),
        ba.GpuIdentityEvidence(source="runner_label", uuid=GPU_UUID, pci_bus_id=PCI, name=GPU_NAME),
        ba.GpuIdentityEvidence(source="nvml", uuid="0", pci_bus_id=PCI, name=GPU_NAME),
        ba.GpuIdentityEvidence(source="nvml", uuid=OTHER_UUID, pci_bus_id=PCI, name=GPU_NAME),
        ba.GpuIdentityEvidence(source="nvml", uuid=GPU_UUID, pci_bus_id="00000000:42:00.0", name=GPU_NAME),
        ba.GpuIdentityEvidence(source="nvml", uuid=GPU_UUID, pci_bus_id=PCI, name="NVIDIA H100 80GB HBM3"),
        None,
    ],
    ids=["cuda-visible-devices", "runner-label", "index-not-uuid", "unpinned-uuid", "wrong-pci", "wrong-model", "missing"],
)
def test_gpu_identity_must_match_pinned_uuid_and_pci(world, gpu):
    world.gpu = gpu
    r = assert_refused(world.run(), "HOST_IDENTITY_UNVERIFIED", world)
    assert r["checks"]["gpu_identity"] == ba.FAIL


def test_pci_bus_id_normalization_accepts_short_domain(world):
    world.gpu = ba.GpuIdentityEvidence(source="nvidia-smi", uuid=GPU_UUID, pci_bus_id="0000:41:00.0", name=GPU_NAME)
    assert world.run().decision == ba.ADMIT


def test_two_allowed_devices_do_not_allow_a_crossed_pair(world):
    other_pci = "00000000:42:00.0"
    world.policy_raw["gpus"].append({"uuid": OTHER_UUID, "pci_bus_id": other_pci})
    world.gpu = replace(world.gpu, pci_bus_id=other_pci)
    assert_refused(world.run(), "HOST_IDENTITY_UNVERIFIED", world)
    assert not world.events


@pytest.mark.parametrize(
    "env",
    [
        {"SZL_BLACKWELL_ADMITTED": "true"},
        {"CUDA_VISIBLE_DEVICES": "0"},
        {"SZL_LIVE_REVIEW_ADMITTED": "1", "FOREVER_HOME_BLACKWELL": "1"},
        {"RUNNER_LABELS": "self-hosted,blackwell,forever-home", "HOSTNAME": "forever-home"},
    ],
)
def test_environment_flags_cannot_bypass(world, monkeypatch, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    world.host_key = OTHER_KEY
    world.sign_with = OTHER_KEY
    assert_refused(world.run(), "HOST_IDENTITY_UNVERIFIED", world)


def test_environment_flags_without_any_evidence_cannot_bypass(world, monkeypatch):
    monkeypatch.setenv("SZL_BLACKWELL_ADMITTED", "true")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    result = world.run(collect_identity=lambda nonce: ba.IdentityBundle(host=None, gpu=None))
    assert_refused(result, "HOST_IDENTITY_UNVERIFIED", world)


def test_module_never_reads_the_environment_or_uses_assert():
    source = (ROOT / "scripts" / "blackwell_admission.py").read_text()
    code_lines = [ln for ln in source.splitlines() if not ln.lstrip().startswith("#")]
    body = "\n".join(code_lines)
    assert "os.environ" not in body
    assert "getenv" not in body
    assert re.search(r"^\s*assert\b", body, re.M) is None


@pytest.mark.parametrize("mode", ["stale", "bad_nonce", "bad_report"])
def test_attestation_stale_or_invalid_refused(world, mode):
    world.attestation_mode = mode
    r = assert_refused(world.run(), "ATTESTATION_STALE", world)
    assert r["facts"]["attestation"] == ba.FAIL
    assert r["checks"]["attestation"] == ba.FAIL
    assert r["checks"]["lease"] == ba.NOT_RUN


def test_attestation_without_verifier_refused(world):
    world.attestation_mode = "fresh"
    result = world.controller(attestation_verifier=None).run(world.request())
    assert_refused(result, "ATTESTATION_STALE", world)


def test_attestation_from_the_future_refused(world):
    world.attestation_mode = "fresh"
    orig = world.collect_identity

    def future(nonce):
        b = orig(nonce)
        att = ba.AttestationEvidence(nonce=nonce, gpu_uuid=GPU_UUID, issued_at=T0 + 60, report=b.attestation.report)
        return ba.IdentityBundle(host=b.host, gpu=b.gpu, attestation=att)

    assert_refused(world.run(collect_identity=future), "ATTESTATION_STALE", world)


def test_attestation_must_match_the_selected_gpu(world):
    world.attestation_mode = "fresh"

    def other_device(nonce):
        bundle = world.collect_identity(nonce)
        return replace(bundle, attestation=replace(bundle.attestation, gpu_uuid=OTHER_UUID))

    assert_refused(world.run(collect_identity=other_device), "ATTESTATION_STALE", world)
    assert not world.events


@pytest.mark.parametrize("age,allowed", [(300, True), (301, False), (-2, True), (-3, False)])
def test_attestation_age_and_skew_boundaries(world, age, allowed):
    world.attestation_mode = "fresh"

    def at_boundary(nonce):
        bundle = world.collect_identity(nonce)
        return replace(bundle, attestation=replace(bundle.attestation, issued_at=T0 - age))

    result = world.run(collect_identity=at_boundary)
    if allowed:
        assert result.decision == ba.ADMIT
        assert result.receipt["facts"]["attestation"] == ba.VERIFIED
    else:
        assert_refused(result, "ATTESTATION_STALE", world)


@pytest.mark.parametrize("stage,code", [("attestation", "ATTESTATION_STALE"),
                                         ("residency", "GPU_RESIDENCY_UNPROVEN")])
def test_nonfinite_clock_cannot_prove_freshness(world, stage, code):
    world.attestation_mode = "fresh"
    controller = world.controller()
    # Simulate one invalid controller reading. The lease clock remains valid.
    readings = iter([float("nan")] if stage == "attestation" else [T0, float("nan")])
    controller.clock = lambda: next(readings, T0)
    assert_refused(controller.run(world.request()), code, world)
    assert not world.generated


# ------------------------------------------------------------------ policy
@pytest.mark.parametrize("field,code", [
    ("lease_ttl_seconds", "LEASE_UNAVAILABLE"),
    ("max_measurement_age_seconds", "GPU_RESIDENCY_UNPROVEN"),
    ("max_attestation_age_seconds", "ATTESTATION_STALE"),
    ("vram_cap_bytes", "VRAM_CAP_EXCEEDED"),
])
@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_policy_bounds_require_integers(world, field, code, value):
    with pytest.raises(ba.AdmissionRefused) as exc:
        ba.parse_policy({**world.policy_raw, field: value})
    assert exc.value.code == code


@pytest.mark.parametrize(
    "mutate, code",
    [
        (lambda p: p["host"].update(host_key_sha256_fingerprints=[]), "HOST_IDENTITY_UNVERIFIED"),
        (lambda p: p["host"].update(host_key_sha256_fingerprints=["0" * 64]), "HOST_IDENTITY_UNVERIFIED"),
        (lambda p: p.update(gpus=[]), "HOST_IDENTITY_UNVERIFIED"),
        (lambda p: p.update(gpus=[{"uuid": "GPU-00000000-0000-0000-0000-000000000000", "pci_bus_id": PCI}]), "HOST_IDENTITY_UNVERIFIED"),
        (lambda p: p.update(schema="other"), "HOST_IDENTITY_UNVERIFIED"),
        (lambda p: p["model"].update(weights_sha256="0" * 64), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p["model"].update(weights_sha256=None), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p["model"].update(weights_sha256="XYZ"), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p["model"].update(weights_sha256="A" * 64), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p["model"].update(manifest_sha256="0" * 64), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p["model"].update(size_bytes=None), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p["model"].update(size_bytes=True), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p["model"].update(total_layers=0), "MODEL_DIGEST_MISMATCH"),
        (lambda p: p.update(vram_cap_bytes=CAP + 1), "VRAM_CAP_EXCEEDED"),
        (lambda p: p.update(lease_ttl_seconds=86400), "LEASE_UNAVAILABLE"),
        (lambda p: p.update(max_measurement_age_seconds=0), "GPU_RESIDENCY_UNPROVEN"),
        (lambda p: p.update(max_attestation_age_seconds=10**6), "ATTESTATION_STALE"),
    ],
)
def test_policy_pins_must_be_real(world, mutate, code):
    raw = copy.deepcopy(world.policy_raw)
    mutate(raw)
    with pytest.raises(ba.AdmissionRefused) as exc:
        ba.parse_policy(raw)
    assert exc.value.code == code


def test_shipped_policy_is_unpopulated_and_refuses():
    path = ROOT / "policy" / "blackwell-admission.policy.json"
    with pytest.raises(ba.AdmissionRefused) as exc:
        ba.load_policy(path)
    assert exc.value.code == "HOST_IDENTITY_UNVERIFIED"
    raw = json.loads(path.read_text())
    assert raw["vram_cap_bytes"] == 28 * 1024**3
    assert raw["status"].startswith("UNPOPULATED")


def test_policy_cli_refuses_shipped_policy_with_nonzero_exit():
    proc = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts" / "blackwell_admission.py"), "--policy", str(ROOT / "policy" / "blackwell-admission.policy.json")],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 3
    receipt = json.loads(proc.stdout)
    assert receipt["decision"] == "REFUSE" and receipt["reason_code"] == "HOST_IDENTITY_UNVERIFIED"
    assert str(ROOT) not in proc.stdout


def test_policy_cli_accepts_valid_synthetic_policy(world, tmp_path):
    p = tmp_path / "policy.json"
    p.write_text(json.dumps(world.policy_raw))
    proc = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts" / "blackwell_admission.py"), "--policy", str(p)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["live_review_hold"] is True


# ------------------------------------------------------------------ 2. lease
def test_flock_contention_refuses_second_holder(world):
    lm = world.lease_manager()
    first = lm.acquire(gpu_uuid=GPU_UUID, owner="owner-a", run_id="run-a", model_sha256=world.weights_sha)
    with pytest.raises(ba.AdmissionRefused) as exc:
        lm.acquire(gpu_uuid=GPU_UUID, owner="owner-b", run_id="run-b", model_sha256=world.weights_sha)
    assert exc.value.code == "LEASE_UNAVAILABLE"
    first.release()
    second = lm.acquire(gpu_uuid=GPU_UUID, owner="owner-b", run_id="run-b", model_sha256=world.weights_sha)
    second.release()


def test_flock_contention_across_processes(world):
    lock = world.lease_dir / f"{GPU_UUID}.lock"
    lock_script = (
        "import fcntl,os,sys,time;fd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT);"
        "fcntl.flock(fd,fcntl.LOCK_EX);print('locked',flush=True);time.sleep(30)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", lock_script, str(lock)],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        result = world.run()
        assert result.reason_code == "LEASE_UNAVAILABLE" and result.output is None
        assert result.receipt["checks"]["lease"] == ba.FAIL
        assert world.events == []
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    assert world.run().decision == ba.ADMIT


def test_unexpired_foreign_record_refuses_even_without_flock(world):
    lm = world.lease_manager()
    held = lm.acquire(gpu_uuid=GPU_UUID, owner="crashed", run_id="run-x", model_sha256=world.weights_sha)
    # Simulate a crashed holder: lock released, record still unexpired.
    fd = held._fd
    held._fd = None
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)
    assert world.run().reason_code == "LEASE_UNAVAILABLE"
    world.clock.t += 61
    assert world.run().decision == ba.ADMIT


def test_malformed_lease_record_fails_closed(world):
    (world.lease_dir / f"{GPU_UUID}.lease.json").write_text("{not json")
    assert world.run().reason_code == "LEASE_UNAVAILABLE"


def test_missing_lease_dir_refused(world, tmp_path):
    controller = world.controller()
    controller.leases = ba.LeaseManager(tmp_path / "nope", ttl_seconds=60, clock=world.clock)
    result = controller.run(world.request())
    assert result.reason_code == "LEASE_UNAVAILABLE" and result.output is None


def test_lease_record_has_all_fields_and_heartbeat_renews(world):
    lm = world.lease_manager()
    held = lm.acquire(gpu_uuid=GPU_UUID, owner="owner-a", run_id="run-a", model_sha256=world.weights_sha)
    raw = json.loads((world.lease_dir / f"{GPU_UUID}.lease.json").read_text())
    assert set(raw) == {"lease_id", "owner", "gpu_uuid", "run_id", "controller_id", "model_sha256",
                        "issued_at", "expires_at", "heartbeat_at", "revoked"}
    assert raw["expires_at"] - raw["issued_at"] == 60 and raw["revoked"] is False
    world.clock.t += 30
    held.heartbeat()
    raw = json.loads((world.lease_dir / f"{GPU_UUID}.lease.json").read_text())
    assert raw["heartbeat_at"] == T0 + 30 and raw["expires_at"] == T0 + 90
    world.clock.t += 61
    with pytest.raises(ba.AdmissionRefused) as exc:
        held.heartbeat()
    assert exc.value.code == "LEASE_EXPIRED"
    held.release()
    assert not (world.lease_dir / f"{GPU_UUID}.lease.json").exists()


def test_lease_expires_before_generation(world):
    orig = world.collect_residency

    def late(handle):
        ev = orig(handle)
        world.clock.t += 61  # TTL elapses between residency proof and generation
        return ba.ResidencyEvidence(**{**ev.__dict__, "measured_at": world.clock.t})

    r = assert_refused(world.run(collect_residency=late), "LEASE_EXPIRED", world)
    assert r["checks"]["lease_before_generation"] == ba.FAIL
    assert world.generated is False


def test_lease_expires_before_receipt_write(world):
    world.on_generate = lambda: setattr(world.clock, "t", world.clock.t + 61)
    r = assert_refused(world.run(), "LEASE_EXPIRED", world)
    assert r["checks"]["lease_before_generation"] == ba.PASS
    assert r["checks"]["lease_before_receipt"] == ba.FAIL
    assert world.generated is True  # generated, but the output is discarded


def test_revoked_lease_refused_before_generation(world):
    def revoke_during_load():
        raw = json.loads((world.lease_dir / f"{GPU_UUID}.lease.json").read_text())
        if world.lease_manager().revoke(gpu_uuid=GPU_UUID, lease_id=raw["lease_id"]) is not True:
            raise AssertionError("revoke failed")

    world.on_load = revoke_during_load
    assert_refused(world.run(), "LEASE_EXPIRED", world)
    assert world.generated is False


def test_revoked_lease_refused_before_receipt(world):
    def revoke():
        raw = json.loads((world.lease_dir / f"{GPU_UUID}.lease.json").read_text())
        world.lease_manager().revoke(gpu_uuid=GPU_UUID, lease_id=raw["lease_id"])

    world.on_generate = revoke
    r = assert_refused(world.run(), "LEASE_EXPIRED", world)
    assert r["checks"]["lease_before_receipt"] == ba.FAIL


def test_stolen_lease_refused(world):
    def steal():
        path = world.lease_dir / f"{GPU_UUID}.lease.json"
        raw = json.loads(path.read_text())
        raw["lease_id"] = "lease-" + "f" * 32
        path.write_text(json.dumps(raw))

    world.on_generate = steal
    result = world.run()
    assert result.reason_code == "LEASE_EXPIRED" and result.output is None


def test_lease_released_on_exception_in_generation(world):
    def explode():
        raise RuntimeError("model crashed reading /home/stephen/secret.gguf")

    world.on_generate = explode
    r = assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)
    assert "/home/stephen" not in json.dumps(r)
    assert ("unload",) in world.events


def test_lease_released_on_exception_in_load(world):
    def explode():
        raise MemoryError("cuda oom")

    world.on_load = explode
    assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)


def test_held_lease_context_manager_releases_on_exception(world):
    lm = world.lease_manager()
    def fail_while_held():
        with lm.acquire(gpu_uuid=GPU_UUID, owner="o", run_id="r", model_sha256=world.weights_sha):
            raise RuntimeError("boom")

    pytest.raises(RuntimeError, fail_while_held)
    assert not list(world.lease_dir.glob("*.lease.json"))
    _assert_lock_free(world.lease_dir, GPU_UUID)


def test_check_after_release_is_expired(world):
    held = world.lease_manager().acquire(gpu_uuid=GPU_UUID, owner="o", run_id="r", model_sha256=world.weights_sha)
    held.release()
    held.release()  # idempotent
    with pytest.raises(ba.AdmissionRefused) as exc:
        held.check()
    assert exc.value.code == "LEASE_EXPIRED"


# ------------------------------------------------------------------ 3. model pin
def test_model_digest_mismatch_refused(world):
    world.model_path.write_bytes(b"X" + world.model_bytes[1:])
    r = assert_refused(world.run(), "MODEL_DIGEST_MISMATCH", world)
    assert r["checks"]["model_digest"] == ba.FAIL
    assert world.events == []


def test_model_wrong_size_refused(world):
    world.model_path.write_bytes(world.model_bytes + b"\0")
    assert_refused(world.run(), "MODEL_DIGEST_MISMATCH", world)


def test_model_missing_refused(world):
    world.model_path.unlink()
    assert_refused(world.run(), "MODEL_DIGEST_MISMATCH", world)


def test_model_symlink_refused(world):
    link = world.tmp / "link.gguf"
    link.symlink_to(world.model_path)
    assert_refused(world.run(model_path=link), "MODEL_DIGEST_MISMATCH", world)


@pytest.mark.parametrize("manifest", [None, "", "0" * 64, "deadbeef", "f" * 64])
def test_manifest_digest_must_match(world, manifest):
    assert_refused(world.run(observed_manifest_sha256=manifest), "MODEL_DIGEST_MISMATCH", world)


def test_model_swapped_after_hash_refused(world):
    def swap():
        tmp = world.model_path.with_suffix(".swap")
        tmp.write_bytes(world.model_bytes)
        os.replace(tmp, world.model_path)

    world.on_load = swap
    r = assert_refused(world.run(), "MODEL_DIGEST_MISMATCH", world)
    assert world.generated is False and ("unload",) in world.events
    assert r["checks"]["model_digest"] == ba.FAIL


@pytest.mark.parametrize(
    "served",
    [
        {"model": "SZL-Qwen2.5-7B-Instruct-Q4_K_M"},
        {"model": "qwen2.5:7b-instruct-q4_K_M", "tag": "latest"},
        {"sha256": "0" * 64, "manifest_sha256": "0" * 64, "size_bytes": 1},
        "SZL-Qwen2.5-7B",
    ],
    ids=["name-only", "tag-only", "all-zero", "string"],
)
def test_endpoint_name_or_tag_only_refused(world, served):
    assert_refused(world.run(model_path=None, endpoint_evidence=served), "MODEL_DIGEST_MISMATCH", world)


def test_endpoint_wrong_digest_refused(world):
    served = {"sha256": "e" * 64, "manifest_sha256": world.manifest_sha, "size_bytes": len(world.model_bytes)}
    assert_refused(world.run(model_path=None, endpoint_evidence=served), "MODEL_DIGEST_MISMATCH", world)


def test_neither_or_both_lanes_refused(world):
    assert_refused(world.run(model_path=None), "MODEL_DIGEST_MISMATCH", world)
    served = {"sha256": world.weights_sha, "manifest_sha256": world.manifest_sha, "size_bytes": len(world.model_bytes)}
    assert_refused(world.run(endpoint_evidence=served), "MODEL_DIGEST_MISMATCH", world)


# ------------------------------------------------------------------ 4. residency
@pytest.mark.parametrize(
    "layers",
    [0, 1, TOTAL_LAYERS - 1, -1, None, True, "29"],
    ids=["zero", "one", "partial", "minus-one", "missing", "bool", "text"],
)
def test_n_gpu_layers_must_be_all_layers(world, layers):
    world.n_gpu_layers = layers
    r = assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)
    assert r["checks"]["gpu_residency"] == ba.FAIL
    assert world.generated is False and ("unload",) in world.events


def test_partially_offloaded_layers_refused(world):
    world.offloaded_layers = TOTAL_LAYERS - 3
    assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)


def test_pid_missing_from_gpu_process_list_refused(world):
    world.process_pid = PID + 1
    assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)


def test_pid_on_other_gpu_refused(world):
    world.process_uuid = OTHER_UUID
    assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)


def test_stale_vram_measurement_refused(world):
    world.measured_offset = 31
    r = assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)
    assert r["facts"]["vram_used_bytes"] == "UNKNOWN"


@pytest.mark.parametrize("age,allowed", [(30, True), (31, False), (-2, True), (-3, False)])
def test_residency_age_and_skew_boundaries(world, age, allowed):
    world.measured_offset = age
    result = world.run()
    if allowed:
        assert result.decision == ba.ADMIT
    else:
        assert_refused(result, "GPU_RESIDENCY_UNPROVEN", world)


@pytest.mark.parametrize("pid", [True, 1.0])
@pytest.mark.parametrize("field", ["evidence", "process"])
def test_residency_requires_integer_pids_even_when_numerically_equal(world, pid, field):
    def collect(handle):
        evidence = world.collect_residency(handle)
        proc = replace(evidence.processes[0], pid=pid if field == "process" else 1)
        return replace(evidence, pid=pid if field == "evidence" else 1, processes=(proc,))

    result = world.run(expected_pid=1, collect_residency=collect)
    assert_refused(result, "GPU_RESIDENCY_UNPROVEN", world)
    assert not world.generated


@pytest.mark.parametrize(
    "measured",
    [None, 0, float("nan"), "now", T0 + 600],
    ids=["missing", "zero", "nan", "text", "future"],
)
def test_missing_or_invalid_measurement_timestamp_refused(world, measured):
    world.measured_at_override = measured
    assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)


@pytest.mark.parametrize("vram", [None, 0, True], ids=["missing", "zero", "bool"])
def test_missing_vram_measurement_refused(world, vram):
    world.vram = vram
    assert_refused(world.run(), "GPU_RESIDENCY_UNPROVEN", world)


def test_28_gib_plus_one_byte_refused(world):
    world.vram = 28 * 1024**3 + 1
    r = assert_refused(world.run(), "VRAM_CAP_EXCEEDED", world)
    assert r["checks"]["vram_cap"] == ba.FAIL
    assert r["checks"]["gpu_residency"] == ba.PASS
    assert r["facts"]["vram_used_bytes"] == 28 * 1024**3 + 1
    assert r["facts"]["vram_cap_bytes"] == 28 * 1024**3
    assert world.generated is False and ("unload",) in world.events


def test_vram_split_across_entries_is_summed(world):
    orig = world.collect_residency

    def split(handle):
        ev = orig(handle)
        procs = (
            ba.ComputeProcess(pid=PID, gpu_uuid=GPU_UUID, used_memory_bytes=20 * GIB),
            ba.ComputeProcess(pid=PID, gpu_uuid=GPU_UUID, used_memory_bytes=9 * GIB),
        )
        return ba.ResidencyEvidence(**{**ev.__dict__, "processes": procs})

    assert_refused(world.run(collect_residency=split), "VRAM_CAP_EXCEEDED", world)


def test_policy_can_tighten_but_not_raise_cap(world):
    world.policy_raw["vram_cap_bytes"] = 8 * GIB
    assert_refused(world.run(), "VRAM_CAP_EXCEEDED", world)


def test_nvidia_smi_probe_parses_identity_and_processes():
    def runner(argv):
        if "--query-gpu=uuid,pci.bus_id,name" in argv:
            return f"{GPU_UUID}, {PCI}, {GPU_NAME}\n"
        return f"{PID}, {GPU_UUID}, 9216\n{PID + 1}, {OTHER_UUID}, [N/A]\n"

    probe = ba.NvidiaSmiProbe(runner=runner, clock=lambda: T0)
    (gpu,) = probe.gpu_identities()
    assert gpu.source == "nvidia-smi" and gpu.uuid == GPU_UUID and gpu.pci_bus_id == PCI
    procs, measured = probe.compute_processes()
    assert measured == T0
    assert procs[0].used_memory_bytes == 9216 * 1024 * 1024
    assert procs[1].used_memory_bytes is None


@pytest.mark.parametrize("output", ["", "garbage-without-commas", "x, y"])
def test_nvidia_smi_probe_bad_identity_output_refuses(output):
    probe = ba.NvidiaSmiProbe(runner=lambda argv: output)
    with pytest.raises(ba.AdmissionRefused) as exc:
        probe.gpu_identities()
    assert exc.value.code == "HOST_IDENTITY_UNVERIFIED"


def test_nvidia_smi_probe_failure_refuses():
    def runner(argv):
        raise FileNotFoundError("nvidia-smi")

    probe = ba.NvidiaSmiProbe(runner=runner)
    with pytest.raises(ba.AdmissionRefused) as exc:
        probe.compute_processes()
    assert exc.value.code == "GPU_RESIDENCY_UNPROVEN"
    with pytest.raises(ba.AdmissionRefused) as exc:
        probe.gpu_identities()
    assert exc.value.code == "HOST_IDENTITY_UNVERIFIED"


# ------------------------------------------------------------------ 5. receipts
def test_refusal_receipt_has_no_secrets_or_raw_paths(world):
    world.host_key = OTHER_KEY
    world.sign_with = OTHER_KEY
    result = world.run(run_id=SECRET_MARKER + "/../../etc/passwd", owner=SECRET_MARKER)
    receipt = result.receipt
    text = json.dumps(receipt)
    assert result.reason_code == "HOST_IDENTITY_UNVERIFIED"
    assert SECRET_MARKER not in text
    assert str(world.tmp) not in text
    assert str(world.model_path) not in text
    assert "/home/" not in text and "/var/" not in text and "/tmp" not in text and "/etc" not in text
    assert receipt["run_id"] == "UNKNOWN"
    assert receipt["reason_detail"] == ba.REASON_DETAIL["HOST_IDENTITY_UNVERIFIED"]
    assert receipt["facts"]["attestation"] == "UNKNOWN"


def test_admitted_receipt_has_no_raw_paths(world):
    text = json.dumps(world.run().receipt)
    assert str(world.tmp) not in text and "synthetic.gguf" not in text


def test_refusal_receipt_keeps_unknown_evidence_unknown(world):
    world.n_gpu_layers = 0
    r = world.run().receipt
    assert r["facts"]["vram_used_bytes"] == "UNKNOWN"
    assert r["facts"]["vram_measured_at"] == "UNKNOWN"
    assert r["checks"]["lease_before_generation"] == "NOT_RUN"
    assert r["checks"]["lease_before_receipt"] == "NOT_RUN"
    assert r["facts"]["attestation"] == "NOT_RUN"
    assert r["facts"]["identity_level"] == "PINNED_HOST_KEY_UUID_PCI_MINIMUM"


def test_admit_receipt_cannot_be_built_with_missing_checks(world):
    full = {c: ba.PASS for c in ba.CHECK_ORDER}
    facts = {"lease_id": "lease-" + "a" * 32, "vram_used_bytes": 1, "vram_measured_at": T0, "model_sha256": world.weights_sha}
    ba.build_receipt(decision=ba.ADMIT, run_id="r1", checks=full, facts=facts, now=T0)
    for name in ba.CHECK_ORDER:
        broken = dict(full)
        broken[name] = ba.UNKNOWN
        with pytest.raises(ba.AdmissionRefused) as exc:
            ba.build_receipt(decision=ba.ADMIT, run_id="r1", checks=broken, facts=facts, now=T0)
        assert exc.value.code == ba.CHECK_CODES[name]
    for key, code in [("lease_id", "LEASE_EXPIRED"), ("vram_used_bytes", "GPU_RESIDENCY_UNPROVEN"), ("model_sha256", "MODEL_DIGEST_MISMATCH")]:
        partial = dict(facts)
        partial.pop(key)
        with pytest.raises(ba.AdmissionRefused) as exc:
            ba.build_receipt(decision=ba.ADMIT, run_id="r1", checks=full, facts=partial, now=T0)
        assert exc.value.code == code


def test_unknown_reason_code_is_coerced_to_fixed_code():
    r = ba.build_receipt(decision="MAYBE", run_id="r", checks={}, facts={}, reason_code="FREE TEXT /etc", now=T0)
    assert r["decision"] == "REFUSE" and r["reason_code"] in ba.REASON_CODES


def test_refusal_produces_no_success_receipt_and_no_output(world):
    world.vram = CAP + 1
    result = world.run()
    assert result.output is None
    on_disk = json.loads((world.tmp / "receipt.json").read_text())
    assert on_disk["admitted"] is False and on_disk["decision"] == "REFUSE"


def test_each_run_gets_a_fresh_lease(world):
    a = world.run().receipt["facts"]["lease_id"]
    b = world.run().receipt["facts"]["lease_id"]
    assert a != b


# ------------------------------------------------------------------ hold stays
def test_live_review_hold_remains_in_workflow_and_reviewer():
    wf = (ROOT / ".github" / "workflows" / "codex-continuous-frontier.yml").read_text()
    review = wf.split("\n  review:\n", 1)[1]
    header, steps = review.split("steps:", 1)
    assert HOLD_IF in header
    first_step = steps.split("- name:", 2)[1]
    assert "Require verified Blackwell admission" in first_step and "exit 1" in first_step
    reviewer = (ROOT / "scripts" / "run_open_frontier_review.py").read_text()
    assert 'raise OpenReviewerError("LIVE_REVIEW_HOLD: verified Blackwell admission unavailable")' in reviewer
    assert "blackwell_admission" not in reviewer  # contract not wired into the live lane yet


def test_shortened_expiry_with_recent_heartbeat_is_expired(world):
    held = world.lease_manager().acquire(gpu_uuid=GPU_UUID, owner="o", run_id="r", model_sha256=world.weights_sha)
    path = world.lease_dir / f"{GPU_UUID}.lease.json"
    raw = json.loads(path.read_text())
    raw["expires_at"] = T0 + 5  # operator shortened the lease; heartbeat is still recent
    path.write_text(json.dumps(raw))
    world.clock.t = T0 + 6
    with pytest.raises(ba.AdmissionRefused) as exc:
        held.check()
    assert exc.value.code == "LEASE_EXPIRED"
    held.release()


# Lease changes and late failures must never produce a success receipt.
@pytest.mark.parametrize("field,value", [
    ("controller_id", "another-controller"),
    ("model_sha256", "a" * 64),
    ("issued_at", T0 - 1),
    ("heartbeat_at", T0 + 1),
    ("expires_at", T0 + 1000),
])
def test_lease_record_changes_discard_output(world, field, value):
    def mutate():
        path = world.lease_dir / f"{GPU_UUID}.lease.json"
        raw = json.loads(path.read_text())
        raw[field] = value
        path.write_text(json.dumps(raw))

    world.on_generate = mutate
    result = world.run()
    assert result.reason_code == "LEASE_EXPIRED" and result.output is None
    assert result.receipt["checks"]["lease_before_receipt"] == ba.FAIL
    _assert_lock_free(world.lease_dir, GPU_UUID)


def test_expired_lease_after_hash_does_not_load(world, monkeypatch):
    original = ba.verify_model_file

    def slow_hash(*args, **kwargs):
        verified = original(*args, **kwargs)
        world.clock.t += 61
        return verified

    monkeypatch.setattr(ba, "verify_model_file", slow_hash)
    assert_refused(world.run(), "LEASE_EXPIRED", world)
    assert world.events == []


def test_cleanup_failure_prevents_admission(world):
    def fail_unload(handle):
        world.events.append(("unload",))
        raise RuntimeError(SECRET_MARKER)

    r = assert_refused(world.run(unload=fail_unload), "GPU_RESIDENCY_UNPROVEN", world)
    assert world.events.count(("unload",)) == 1
    assert SECRET_MARKER not in json.dumps(r)


def test_receipt_write_failure_is_observable_and_redacted(world, monkeypatch):
    def fail_write(receipt, path):
        raise OSError(SECRET_MARKER)

    monkeypatch.setattr(ba, "write_receipt", fail_write)
    world.n_gpu_layers = 0
    result = world.run()
    assert result.decision == ba.REFUSE and result.output is None
    assert result.reason_code == "GPU_RESIDENCY_UNPROVEN"
    assert result.receipt["receipt_write_failed"] is True
    assert SECRET_MARKER not in json.dumps(result.receipt)
    _assert_lock_free(world.lease_dir, GPU_UUID)


def test_lower_policy_cap_is_recorded_in_receipt(world):
    world.policy_raw["vram_cap_bytes"] = 8 * GIB
    r = assert_refused(world.run(), "VRAM_CAP_EXCEEDED", world)
    assert r["facts"]["vram_cap_bytes"] == 8 * GIB


def test_heartbeat_and_revocation_are_serialized(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    lm = world.lease_manager()
    writing, resume, attempt = Event(), Event(), Event()
    original = ba._atomic_write_json

    def pause_renewal(path, payload):
        if payload.get("heartbeat_at") == T0 + 10 and not payload.get("revoked"):
            writing.set()
            if not resume.wait(5):
                raise RuntimeError("heartbeat did not resume")
        original(path, payload)

    def revoke():
        attempt.set()
        return lm.revoke(gpu_uuid=GPU_UUID, lease_id=held.lease_id)

    with lm.acquire(gpu_uuid=GPU_UUID, owner="o", run_id="r", model_sha256=world.weights_sha) as held:
        world.clock.t += 10
        monkeypatch.setattr(ba, "_atomic_write_json", pause_renewal)
        with ThreadPoolExecutor(max_workers=2) as pool:
            renewal = pool.submit(held.heartbeat)
            try:
                assert writing.wait(2)
                revocation = pool.submit(revoke)
                assert attempt.wait(2)
                # The renewer owns the metadata transaction until its write completes.
                from concurrent.futures import TimeoutError as WaitTimeout
                with pytest.raises(WaitTimeout):
                    revocation.result(timeout=0.1)
            finally:
                resume.set()
            renewal.result(timeout=2)
            assert revocation.result(timeout=2) is True
        with pytest.raises(ba.AdmissionRefused) as exc:
            held.check()
        assert exc.value.code == ba.LEASE_EXPIRED


def test_manager_cannot_issue_a_longer_lease_than_policy(world):
    controller = world.controller()
    controller.leases = ba.LeaseManager(world.lease_dir, ttl_seconds=61, clock=world.clock)
    assert_refused(controller.run(world.request()), "LEASE_UNAVAILABLE", world)
    assert world.events == []


def test_short_writes_complete_before_publication(world, monkeypatch):
    original = os.write
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", lambda fd, data: original(fd, data[:15]))
        result = world.run()
    assert result.decision == ba.ADMIT
    assert json.loads((world.tmp / "receipt.json").read_text()) == result.receipt


def test_interrupted_write_preserves_old_file_and_removes_temp(tmp_path, monkeypatch):
    target = tmp_path / "original.json"
    target.write_text("{}")
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", lambda fd, data: 0)
        with pytest.raises(OSError):
            ba._atomic_write_json(target, {"changed": True})
    assert target.read_text() == "{}"
    assert list(tmp_path.iterdir()) == [target]


def test_expiry_during_unload_blocks_success(world):
    def slow_unload(handle):
        world.clock.t += 61

    r = assert_refused(world.run(unload=slow_unload), "LEASE_EXPIRED", world)
    assert r["checks"]["lease_before_receipt"] == ba.FAIL
