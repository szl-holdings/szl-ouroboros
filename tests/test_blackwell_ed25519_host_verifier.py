"""Negative tests for the built-in pinned Ed25519 host-key verifier (PR #92 blocker 1).

Synthetic in-process keys only. No real forever-home key, GPU, or receipt is used.
"""
import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_blackwell_admission as base  # noqa: E402

ba = base.ba

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402


def raw_pub(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class EdWorld(base.World):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.ed_key = Ed25519PrivateKey.generate()
        self.ed_pub = raw_pub(self.ed_key)
        self.signer = self.ed_key
        self.domain = ba.HOST_ATTESTATION_DOMAIN
        self.sig_override = None
        self.host_key = self.ed_pub
        self.policy_raw["host"] = {
            "host_key_sha256_fingerprints": [hashlib.sha256(self.ed_pub).hexdigest()],
            "host_key_ed25519_public_keys": [self.ed_pub.hex()],
        }

    def collect_identity(self, nonce):
        echoed = self.nonce_override if self.nonce_override is not None else nonce
        payload = {"challenge_nonce": nonce, "context": ba.HOST_ATTESTATION_CONTEXT,
                   "host_public_key_sha256": hashlib.sha256(self.host_key).hexdigest()
                   if isinstance(self.host_key, bytes) and self.host_key else "0" * 64}
        msg = self.domain + json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        sig = self.signer.sign(msg) if self.sig_override is None else self.sig_override
        host = ba.HostIdentityEvidence(source=self.host_source, public_key=self.host_key, nonce=echoed, signature=sig)
        return ba.IdentityBundle(host=host, gpu=self.gpu, attestation=None)

    def controller(self, **kw):
        policy = ba.parse_policy(self.policy_raw)
        leases = ba.LeaseManager(self.lease_dir, ttl_seconds=policy.lease_ttl_seconds, clock=self.clock)
        kw.setdefault("attestation_verifier", base.fake_attestation_verifier)
        return ba.BlackwellAdmissionController(policy, lease_manager=leases, clock=self.clock, **kw)

    def run(self):
        return self.controller().run(self.request())


@pytest.fixture
def ew(tmp_path):
    return EdWorld(tmp_path)


def refused(result, world):
    assert result.decision == ba.REFUSE
    assert result.exit_code == 3
    assert result.reason_code == "HOST_IDENTITY_UNVERIFIED"
    assert result.output is None
    assert result.receipt["admitted"] is False
    assert result.receipt["live_review_hold"] is True
    assert result.receipt["authority"] == "NONE"
    assert world.generated is False


def test_default_verifier_admits_valid_ed25519_signature(ew):
    result = ew.run()
    assert result.decision == ba.ADMIT, result.receipt
    assert result.receipt["facts"]["host_verifier_id"] == "ed25519-pinned-v1"
    assert result.receipt["live_review_hold"] is True
    assert result.receipt["authority"] == "NONE"


def test_garbage_signature_refused(ew):
    ew.sig_override = b"\x00" * 64
    refused(ew.run(), ew)


def test_random_garbage_signature_refused(ew):
    ew.sig_override = b"garbage-signature"
    refused(ew.run(), ew)


def test_hmac_stand_in_signature_refused(ew):
    nonce_holder = {}
    original = ew.collect_identity

    def collect(nonce):
        nonce_holder["n"] = nonce
        bundle = original(nonce)
        sig = hmac.new(ew.ed_pub, nonce.encode(), hashlib.sha256).digest()
        host = ba.HostIdentityEvidence(source="host_key_signature", public_key=ew.ed_pub, nonce=nonce, signature=sig)
        return ba.IdentityBundle(host=host, gpu=bundle.gpu)
    ew.collect_identity = collect
    refused(ew.controller().run(ew.request()), ew)


def test_wrong_key_signature_refused(ew):
    ew.signer = Ed25519PrivateKey.generate()
    refused(ew.run(), ew)


def test_unpinned_presented_key_refused(ew):
    other = Ed25519PrivateKey.generate()
    ew.host_key = raw_pub(other)
    ew.signer = other
    refused(ew.run(), ew)


@pytest.mark.parametrize("bad", [b"", b"k" * 31, b"k" * 33, b"k" * 64])
def test_non_32_byte_presented_key_refused(ew, bad):
    ew.host_key = bad
    ew.sig_override = b"\x01" * 64
    refused(ew.run(), ew)


@pytest.mark.parametrize("domain", [b"", b"SZL-LEGACY-PER-CANDIDATE-TRAINING-ADMISSION-V1\x00",
                                    b"SZL-RECEIPTAGENT-V4-SUPERVISED-GPU-SMOKE-V1\x00"])
def test_cross_context_signature_refused(ew, domain):
    ew.domain = domain
    refused(ew.run(), ew)


def test_signature_over_raw_nonce_refused(ew):
    original = ew.collect_identity

    def collect(nonce):
        bundle = original(nonce)
        host = ba.HostIdentityEvidence(source="host_key_signature", public_key=ew.ed_pub, nonce=nonce,
                                       signature=ew.ed_key.sign(nonce.encode()))
        return ba.IdentityBundle(host=host, gpu=bundle.gpu)
    ew.collect_identity = collect
    refused(ew.controller().run(ew.request()), ew)


def test_signature_bound_to_other_key_fingerprint_refused(ew):
    original = ew.collect_identity

    def collect(nonce):
        bundle = original(nonce)
        payload = {"challenge_nonce": nonce, "context": ba.HOST_ATTESTATION_CONTEXT,
                   "host_public_key_sha256": hashlib.sha256(b"other").hexdigest()}
        msg = ba.HOST_ATTESTATION_DOMAIN + json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        host = ba.HostIdentityEvidence(source="host_key_signature", public_key=ew.ed_pub, nonce=nonce,
                                       signature=ew.ed_key.sign(msg))
        return ba.IdentityBundle(host=host, gpu=bundle.gpu)
    ew.collect_identity = collect
    refused(ew.controller().run(ew.request()), ew)


def test_replayed_nonce_refused(ew):
    ew.nonce_override = "b" * 64
    refused(ew.run(), ew)


@pytest.mark.parametrize("nonce", [None, "a" * 32, "a" * 63, "a" * 65, "F" * 64, "z" * 64, "a" * 63 + "\n"])
def test_malformed_challenge_stops_before_identity_collection(ew, nonce):
    calls = []
    request = ew.request(collect_identity=calls.append)
    refused(ew.controller(nonce_factory=lambda: nonce).run(request), ew)
    assert calls == []
    assert ew.events == []


@pytest.mark.parametrize("nonce", ["a" * 32, "a" * 65, "A" * 64, "g" * 64])
def test_verifier_and_identity_contract_agree_on_nonce_shape(ew, nonce):
    host = ew.collect_identity(nonce).host
    policy = ba.parse_policy(ew.policy_raw)
    verifier = ba.Ed25519PinnedHostVerifier(policy)
    assert verifier(host.public_key, nonce, host.signature) is False
    with pytest.raises(ba.AdmissionRefused) as exc:
        ba.verify_host_identity(policy, host, challenge_nonce=nonce, signature_verifier=verifier)
    assert exc.value.code == ba.HOST_IDENTITY_UNVERIFIED


def test_invalid_echo_refuses_without_exposing_encoding_error(ew):
    ew.nonce_override = "\ud800"
    nonce = "b" * 64
    host = ew.collect_identity(nonce).host
    policy = ba.parse_policy(ew.policy_raw)
    with pytest.raises(ba.AdmissionRefused) as exc:
        ba.verify_host_identity(
            policy, host, challenge_nonce=nonce, signature_verifier=ba.Ed25519PinnedHostVerifier(policy)
        )
    assert exc.value.code == ba.HOST_IDENTITY_UNVERIFIED


def test_policy_without_pinned_public_key_refused(ew):
    del ew.policy_raw["host"]["host_key_ed25519_public_keys"]
    refused(ew.run(), ew)


def test_policy_empty_pinned_public_keys_refused(ew):
    ew.policy_raw["host"]["host_key_ed25519_public_keys"] = []
    refused(ew.run(), ew)


@pytest.mark.parametrize("bad", ["", "00", "zz" * 32, "AB" * 32, 5, None, "00" * 31, "00" * 33])
def test_policy_malformed_pinned_key_refused(ew, bad):
    ew.policy_raw["host"]["host_key_ed25519_public_keys"] = [bad]
    with pytest.raises(ba.AdmissionRefused) as exc:
        ba.parse_policy(ew.policy_raw)
    assert exc.value.code == "HOST_IDENTITY_UNVERIFIED"


def test_policy_pinned_key_not_matching_fingerprint_refused(ew):
    other = raw_pub(Ed25519PrivateKey.generate())
    ew.policy_raw["host"]["host_key_ed25519_public_keys"] = [other.hex()]
    with pytest.raises(ba.AdmissionRefused):
        ba.parse_policy(ew.policy_raw)


def test_explicit_none_verifier_still_refused(ew):
    result = ew.controller(host_signature_verifier=None).run(ew.request())
    refused(result, ew)
    assert result.receipt["facts"]["host_verifier_id"] == "none"


def test_injected_verifier_is_labelled_unreviewed(ew):
    result = ew.controller(host_signature_verifier=lambda *a: True, allow_unreviewed_host_verifier=True).run(ew.request())
    assert result.receipt["facts"]["host_verifier_id"] == "injected-unreviewed"


@pytest.mark.parametrize("verifier", [lambda *a: True, lambda *a: False, object()])
def test_default_construction_refuses_injected_verifier(ew, verifier):
    with pytest.raises(ba.AdmissionRefused) as exc:
        ew.controller(host_signature_verifier=verifier)
    assert exc.value.code == "HOST_IDENTITY_UNVERIFIED"


@pytest.mark.parametrize("flag", [False, None, 1, "true", "True", "yes", [True]])
def test_injected_verifier_opt_in_must_be_boolean_true(ew, flag):
    with pytest.raises(ba.AdmissionRefused) as exc:
        ew.controller(host_signature_verifier=lambda *a: True, allow_unreviewed_host_verifier=flag)
    assert exc.value.code == "HOST_IDENTITY_UNVERIFIED"


def test_default_pinned_verifier_needs_no_opt_in(ew):
    result = ew.run()
    assert result.receipt["facts"]["host_verifier_id"] == "ed25519-pinned-v1"


def test_opt_in_flag_does_not_weaken_pinned_default(ew):
    ew.sig_override = b"\x00" * 64
    result = ew.controller(allow_unreviewed_host_verifier=True).run(ew.request())
    refused(result, ew)
    assert result.receipt["facts"]["host_verifier_id"] == "ed25519-pinned-v1"


def test_missing_crypto_backend_refuses_valid_signature(ew, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_crypto(name, *a, **k):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ImportError("cryptography unavailable")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_crypto)
    result = ew.run()
    refused(result, ew)
    assert result.receipt["facts"]["host_verifier_id"] == "ed25519-pinned-v1"


def test_shipped_policy_stays_empty_and_refuses():
    raw = json.loads((ROOT / "policy" / "blackwell-admission.policy.json").read_text())
    assert raw["host"]["host_key_sha256_fingerprints"] == []
    assert "host_key_ed25519_public_keys" not in raw["host"]
    assert raw["gpus"] == []
    with pytest.raises(ba.AdmissionRefused):
        ba.load_policy(ROOT / "policy" / "blackwell-admission.policy.json")


def test_live_review_hold_intact():
    text = (ROOT / "scripts" / "run_open_frontier_review.py").read_text()
    assert "LIVE_REVIEW_HOLD" in text
    wf = (ROOT / ".github" / "workflows" / "codex-continuous-frontier.yml").read_text()
    assert "if: " + "$" + "{{ false }}" in wf


def test_no_assert_in_controller():
    import ast
    tree = ast.parse((ROOT / "scripts" / "blackwell_admission.py").read_text())
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Assert)]
