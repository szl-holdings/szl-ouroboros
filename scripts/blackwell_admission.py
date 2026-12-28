#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Blackwell admission controller contract (fail closed, fixed reason codes).

This module is the contract that a live open-weight frontier review must pass
before it may run on Stephen's local RTX PRO 6000 Blackwell host
('forever-home'). It implements the five sections of the reviewed spec:

1. Trusted host/device identity: a pinned host-key fingerprint held by the
   verifier, proven by a signature over a fresh controller nonce; a pinned GPU
   UUID + PCI bus ID allowlist read from NVML/nvidia-smi; optional device
   attestation with nonce and freshness. Runner labels, hostnames,
   CUDA_VISIBLE_DEVICES and *_ADMITTED / *_BLACKWELL flags are never
   evidence. This module never reads the process environment.
2. Atomic exclusive lease: an flock-backed lock keyed by GPU UUID plus an
   atomically replaced lease record with a short TTL and heartbeat. Ownership is
   re-checked before generation and before the receipt is written, and the
   lease is released on every exit path.
3. Exact model SHA-256 pin: weights digest, manifest/revision digest and exact
   byte size from reviewed policy; the actual file is hashed immediately before
   load and re-identified after load. The endpoint lane must prove the served
   digest; a model name or tag is not a digest.
4. GPU residency: every layer offloaded, the process present in the compute
   process list of the pinned GPU UUID, a fresh VRAM measurement, and Stephen's
   28 GiB per-process VRAM cap enforced (not just reported).
5. Fail-closed refusal: any missing, stale, mismatched, unverifiable or erroring
   check gives REFUSE with one fixed reason code, a non-zero exit, no review
   output and no success receipt. Receipts carry no secrets and no raw paths.

Live review stays on LIVE_REVIEW_HOLD (see scripts/run_open_frontier_review.py
and the disabled 'review' job in .github/workflows/codex-continuous-frontier.yml).
This contract is not wired into a live lane and grants no execution authority
by itself; the shipped policy is unpopulated and refuses. Lifting the hold
needs real forever-home pins, independent review and Stephen's explicit
approval (docs/BLACKWELL_ADMISSION_CONTRACT.md).

Security checks never rely on assert (safe under python -O).
The default host verifier requires cryptography. The lease requires POSIX fcntl.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:  # POSIX only; absence is a refusal, never a fallback.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX hosts
    fcntl = None  # type: ignore[assignment]

SCHEMA = "szl.ouroboros.blackwell-admission.receipt.v1"
POLICY_SCHEMA = "szl.ouroboros.blackwell-admission.policy.v1"
CONTROLLER_ID = "szl-ouroboros.blackwell-admission.v1"

# ---------------------------------------------------------------- fixed codes
HOST_IDENTITY_UNVERIFIED = "HOST_IDENTITY_UNVERIFIED"
LEASE_UNAVAILABLE = "LEASE_UNAVAILABLE"
LEASE_EXPIRED = "LEASE_EXPIRED"
MODEL_DIGEST_MISMATCH = "MODEL_DIGEST_MISMATCH"
GPU_RESIDENCY_UNPROVEN = "GPU_RESIDENCY_UNPROVEN"
VRAM_CAP_EXCEEDED = "VRAM_CAP_EXCEEDED"
ATTESTATION_STALE = "ATTESTATION_STALE"

REASON_CODES: Tuple[str, ...] = (
    HOST_IDENTITY_UNVERIFIED,
    LEASE_UNAVAILABLE,
    LEASE_EXPIRED,
    MODEL_DIGEST_MISMATCH,
    GPU_RESIDENCY_UNPROVEN,
    VRAM_CAP_EXCEEDED,
    ATTESTATION_STALE,
)

# Fixed, path-free explanation per code. Exception text never reaches a receipt.
REASON_DETAIL: Dict[str, str] = {
    HOST_IDENTITY_UNVERIFIED: "pinned host key or pinned GPU UUID/PCI identity not proven",
    LEASE_UNAVAILABLE: "exclusive GPU lease could not be acquired",
    LEASE_EXPIRED: "GPU lease expired, revoked, lost or not owned by this run",
    MODEL_DIGEST_MISMATCH: "model weights/manifest digest or size not proven against the pin",
    GPU_RESIDENCY_UNPROVEN: "full GPU residency on the pinned GPU not proven by a fresh measurement",
    VRAM_CAP_EXCEEDED: "per-process VRAM above the 28 GiB forever-home cap",
    ATTESTATION_STALE: "device attestation stale, mismatched or unverifiable",
}

ADMIT = "ADMIT"
REFUSE = "REFUSE"
PASS = "PASS"
FAIL = "FAIL"
NOT_RUN = "NOT_RUN"
UNKNOWN = "UNKNOWN"
VERIFIED = "VERIFIED"

EXIT_ADMIT = 0
EXIT_REFUSE = 3

MIN_IDENTITY_LABEL = "PINNED_HOST_KEY_UUID_PCI_MINIMUM"
ATTESTED_IDENTITY_LABEL = "PINNED_HOST_KEY_UUID_PCI_PLUS_DEVICE_ATTESTATION"

# Stephen's forever-home cap (confirmed Dec 20, 2026): 28 GiB per process.
VRAM_CAP_BYTES = 28 * 1024**3

DEFAULT_LEASE_TTL_SECONDS = 120
MAX_LEASE_TTL_SECONDS = 600
DEFAULT_MAX_MEASUREMENT_AGE_SECONDS = 30
MAX_MEASUREMENT_AGE_SECONDS = 120
DEFAULT_MAX_ATTESTATION_AGE_SECONDS = 300
MAX_ATTESTATION_AGE_SECONDS = 900
CLOCK_SKEW_SECONDS = 2.0

HOST_EVIDENCE_SOURCE = "host_key_signature"
GPU_EVIDENCE_SOURCES = frozenset({"nvml", "nvidia-smi"})
# Never evidence, whatever their value.
BYPASS_SOURCES = frozenset(
    {"env", "environment", "flag", "hostname", "runner_label", "cuda_visible_devices"}
)

CHECK_ORDER: Tuple[str, ...] = (
    "host_identity",
    "gpu_identity",
    "attestation",
    "lease",
    "model_digest",
    "gpu_residency",
    "vram_cap",
    "lease_before_generation",
    "lease_before_receipt",
)
CHECK_CODES: Dict[str, str] = {
    "host_identity": HOST_IDENTITY_UNVERIFIED,
    "gpu_identity": HOST_IDENTITY_UNVERIFIED,
    "attestation": ATTESTATION_STALE,
    "lease": LEASE_UNAVAILABLE,
    "model_digest": MODEL_DIGEST_MISMATCH,
    "gpu_residency": GPU_RESIDENCY_UNPROVEN,
    "vram_cap": VRAM_CAP_EXCEEDED,
    "lease_before_generation": LEASE_EXPIRED,
    "lease_before_receipt": LEASE_EXPIRED,
}

_HEX64 = re.compile(r"[0-9a-f]{64}")
_GPU_UUID = re.compile(r"GPU-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PCI = re.compile(r"([0-9A-Fa-f]{4,8}):([0-9A-Fa-f]{2}):([0-9A-Fa-f]{2})\.([0-7])")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@:+-]{0,127}")
_LEASE_ID = re.compile(r"lease-[0-9a-f]{32}")


class AdmissionRefused(Exception):
    """Fail-closed refusal carrying exactly one fixed reason code."""

    def __init__(self, code: str, stage: str = "admission") -> None:
        if code not in REASON_CODES:
            # An unknown code is itself a contract fault; refuse on identity.
            code = HOST_IDENTITY_UNVERIFIED
        self.code = code
        self.stage = stage if isinstance(stage, str) and _TOKEN.fullmatch(stage) else "admission"
        super().__init__(f"{code}: {REASON_DETAIL[code]}")


# ---------------------------------------------------------------- validators
def is_pinned_digest(value: Any) -> bool:
    """A real SHA-256 pin: 64 lowercase hex chars, not all zero."""
    return (
        isinstance(value, str)
        and _HEX64.fullmatch(value) is not None
        and value != "0" * 64
    )


def normalize_gpu_uuid(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("GPU-"):
        return None
    text = "GPU-" + text[4:].lower()
    return text if _GPU_UUID.fullmatch(text) else None


def normalize_pci_bus_id(value: Any) -> Optional[str]:
    """Normalize to nvidia-smi form DDDDDDDD:BB:DD.F (uppercase hex)."""
    if not isinstance(value, str):
        return None
    match = _PCI.fullmatch(value.strip())
    if match is None:
        return None
    domain, bus, device, function = match.groups()
    return f"{int(domain, 16):08X}:{bus.upper()}:{device.upper()}.{function}"


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_time(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) > 0
    )


def _safe_token(value: Any) -> str:
    if isinstance(value, str) and _TOKEN.fullmatch(value) and "/" not in value and "\\" not in value:
        return value
    return UNKNOWN


def _iso(ts: Any) -> str:
    if not _is_time(ts):
        return UNKNOWN
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _digest_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


# ---------------------------------------------------------------- policy
@dataclass(frozen=True)
class GpuPin:
    uuid: str
    pci_bus_id: str


@dataclass(frozen=True)
class ModelPin:
    weights_sha256: str
    manifest_sha256: str
    size_bytes: int
    total_layers: int
    label: str


@dataclass(frozen=True)
class AdmissionPolicy:
    host_key_fingerprints: Tuple[str, ...]
    gpus: Tuple[GpuPin, ...]
    model: ModelPin
    lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS
    max_measurement_age_seconds: int = DEFAULT_MAX_MEASUREMENT_AGE_SECONDS
    max_attestation_age_seconds: int = DEFAULT_MAX_ATTESTATION_AGE_SECONDS
    vram_cap_bytes: int = VRAM_CAP_BYTES
    # Raw 32-byte Ed25519 host public keys pinned by reviewed policy (hex-decoded).
    # Empty means the built-in Ed25519 verifier refuses. Never populated by this patch.
    host_key_ed25519_public_keys: Tuple[bytes, ...] = ()


def _bounded_int(raw: Mapping[str, Any], key: str, default: int, upper: int, code: str) -> int:
    value = raw.get(key, default)
    if not _is_int(value) or value <= 0 or value > upper:
        raise AdmissionRefused(code, "policy")
    return value


def parse_policy(raw: Any) -> AdmissionPolicy:
    """Validate a reviewed policy mapping. Anything unpinned refuses."""
    if not isinstance(raw, Mapping) or raw.get("schema") != POLICY_SCHEMA:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")

    host = raw.get("host")
    fps = host.get("host_key_sha256_fingerprints") if isinstance(host, Mapping) else None
    if not isinstance(fps, list) or not fps or not all(is_pinned_digest(fp) for fp in fps):
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")

    gpus_raw = raw.get("gpus")
    if not isinstance(gpus_raw, list) or not gpus_raw:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")
    gpus: List[GpuPin] = []
    for entry in gpus_raw:
        if not isinstance(entry, Mapping):
            raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")
        uuid = normalize_gpu_uuid(entry.get("uuid"))
        pci = normalize_pci_bus_id(entry.get("pci_bus_id"))
        if uuid is None or pci is None or uuid == "GPU-00000000-0000-0000-0000-000000000000":
            raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")
        gpus.append(GpuPin(uuid=uuid, pci_bus_id=pci))

    model = raw.get("model")
    if not isinstance(model, Mapping):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "policy")
    weights = model.get("weights_sha256")
    manifest = model.get("manifest_sha256")
    size = model.get("size_bytes")
    layers = model.get("total_layers")
    label = _safe_token(model.get("label"))
    if (
        not is_pinned_digest(weights)
        or not is_pinned_digest(manifest)
        or not _is_int(size)
        or size <= 0
        or not _is_int(layers)
        or layers <= 0
    ):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "policy")

    cap = raw.get("vram_cap_bytes", VRAM_CAP_BYTES)
    if not _is_int(cap) or cap <= 0 or cap > VRAM_CAP_BYTES:
        # Policy may tighten the cap, never raise it above 28 GiB.
        raise AdmissionRefused(VRAM_CAP_EXCEEDED, "policy")

    pinned_keys: List[bytes] = []
    raw_keys = host.get("host_key_ed25519_public_keys", []) if isinstance(host, Mapping) else None
    if not isinstance(raw_keys, list):
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")
    for item in raw_keys:
        if not isinstance(item, str) or _HEX64.fullmatch(item) is None:
            raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")
        key_bytes = bytes.fromhex(item)
        if len(key_bytes) != 32 or hashlib.sha256(key_bytes).hexdigest() not in fps:
            raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")
        pinned_keys.append(key_bytes)

    return AdmissionPolicy(
        host_key_ed25519_public_keys=tuple(pinned_keys),
        host_key_fingerprints=tuple(fps),
        gpus=tuple(gpus),
        model=ModelPin(
            weights_sha256=weights,
            manifest_sha256=manifest,
            size_bytes=size,
            total_layers=layers,
            label=label,
        ),
        lease_ttl_seconds=_bounded_int(
            raw, "lease_ttl_seconds", DEFAULT_LEASE_TTL_SECONDS, MAX_LEASE_TTL_SECONDS, LEASE_UNAVAILABLE
        ),
        max_measurement_age_seconds=_bounded_int(
            raw,
            "max_measurement_age_seconds",
            DEFAULT_MAX_MEASUREMENT_AGE_SECONDS,
            MAX_MEASUREMENT_AGE_SECONDS,
            GPU_RESIDENCY_UNPROVEN,
        ),
        max_attestation_age_seconds=_bounded_int(
            raw,
            "max_attestation_age_seconds",
            DEFAULT_MAX_ATTESTATION_AGE_SECONDS,
            MAX_ATTESTATION_AGE_SECONDS,
            ATTESTATION_STALE,
        ),
        vram_cap_bytes=cap,
    )


def load_policy(path: Path) -> AdmissionPolicy:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy") from None
    return parse_policy(raw)


# ---------------------------------------------------------------- 1. identity
SignatureVerifier = Callable[[bytes, str, bytes], bool]
AttestationVerifier = Callable[[bytes, str, str], bool]


@dataclass(frozen=True)
class HostIdentityEvidence:
    """Host public key plus its signature over the controller's nonce."""

    source: str
    public_key: bytes
    nonce: str
    signature: bytes


@dataclass(frozen=True)
class GpuIdentityEvidence:
    source: str
    uuid: str
    pci_bus_id: str
    name: str


@dataclass(frozen=True)
class AttestationEvidence:
    nonce: str
    gpu_uuid: str
    issued_at: float
    report: bytes


@dataclass(frozen=True)
class IdentityBundle:
    host: Optional[HostIdentityEvidence]
    gpu: Optional[GpuIdentityEvidence]
    attestation: Optional[AttestationEvidence] = None


HOST_VERIFIER_ID = "ed25519-pinned-v1"
HOST_VERIFIER_INJECTED = "injected-unreviewed"
HOST_VERIFIER_NONE = "none"
HOST_ATTESTATION_DOMAIN = b"SZL-OUROBOROS-BLACKWELL-HOST-ATTESTATION-V1\x00"
HOST_ATTESTATION_CONTEXT = "SZL-OUROBOROS-BLACKWELL-HOST-ATTESTATION-V1"
_USE_PINNED_ED25519 = object()


def _valid_challenge(value: Any) -> bool:
    """Accept exactly the ASCII representation produced by secrets.token_hex(32)."""
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def host_attestation_message(public_key: bytes, challenge_nonce: str) -> bytes:
    """Domain-separated canonical bytes the host key must sign.

    DOMAIN || canonical JSON {challenge_nonce, context, host_public_key_sha256}.
    The domain differs from every SZL receipt/admission signing domain, and the
    key fingerprint is bound so a signature cannot be replayed for another key.
    """
    payload = {
        "challenge_nonce": challenge_nonce,
        "context": HOST_ATTESTATION_CONTEXT,
        "host_public_key_sha256": hashlib.sha256(public_key).hexdigest(),
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return HOST_ATTESTATION_DOMAIN + body


class Ed25519PinnedHostVerifier:
    """Real Ed25519 host-key verifier bound to the 32-byte keys pinned in policy.

    Returns exactly True only when the presented public key is byte-identical to a
    pinned 32-byte key whose SHA-256 is a pinned fingerprint, and the 64-byte
    signature verifies over the domain-separated canonical host-attestation
    payload for this challenge nonce. Any other input, a missing or incompatible
    crypto backend, or any exception returns False (fail closed).
    """

    verifier_id = HOST_VERIFIER_ID

    def __init__(self, policy: "AdmissionPolicy") -> None:
        self._keys: Tuple[bytes, ...] = tuple(
            k for k in getattr(policy, "host_key_ed25519_public_keys", ()) if isinstance(k, bytes) and len(k) == 32
        )
        self._fingerprints: Tuple[str, ...] = tuple(getattr(policy, "host_key_fingerprints", ()) or ())

    def __call__(self, public_key: Any, challenge_nonce: Any, signature: Any) -> bool:
        if not self._keys:
            return False
        if not isinstance(public_key, bytes) or len(public_key) != 32:
            return False
        if not isinstance(signature, bytes) or len(signature) != 64:
            return False
        if not _valid_challenge(challenge_nonce):
            return False
        fingerprint = hashlib.sha256(public_key).hexdigest()
        if not any(_digest_eq(fp, fingerprint) for fp in self._fingerprints):
            return False
        if not any(hmac.compare_digest(k, public_key) for k in self._keys):
            return False
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        except Exception:
            return False
        try:
            Ed25519PublicKey.from_public_bytes(public_key).verify(
                signature, host_attestation_message(public_key, challenge_nonce)
            )
        except InvalidSignature:
            return False
        except Exception:
            return False
        return True


def verify_host_identity(
    policy: AdmissionPolicy,
    evidence: Any,
    *,
    challenge_nonce: str,
    signature_verifier: Optional[SignatureVerifier],
) -> str:
    """Return the pinned host-key fingerprint proven by a fresh signature."""
    if not isinstance(evidence, HostIdentityEvidence):
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    if evidence.source in BYPASS_SOURCES or evidence.source != HOST_EVIDENCE_SOURCE:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    if not isinstance(evidence.public_key, bytes) or not evidence.public_key:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    if not isinstance(evidence.signature, bytes) or not evidence.signature:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    if (
        not _valid_challenge(evidence.nonce)
        or not _valid_challenge(challenge_nonce)
        or not hmac.compare_digest(evidence.nonce, challenge_nonce)
    ):
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    fingerprint = hashlib.sha256(evidence.public_key).hexdigest()
    pinned = False
    for candidate in policy.host_key_fingerprints:
        if _digest_eq(candidate, fingerprint):
            pinned = True
    if not pinned:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    if not callable(signature_verifier):
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    try:
        ok = signature_verifier(evidence.public_key, challenge_nonce, evidence.signature)
    except Exception:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity") from None
    if ok is not True:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
    return fingerprint


def verify_gpu_identity(policy: AdmissionPolicy, evidence: Any) -> GpuPin:
    """GPU UUID + PCI bus ID read from NVML/nvidia-smi, against the allowlist."""
    if not isinstance(evidence, GpuIdentityEvidence):
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity")
    if evidence.source in BYPASS_SOURCES or evidence.source not in GPU_EVIDENCE_SOURCES:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity")
    uuid = normalize_gpu_uuid(evidence.uuid)
    pci = normalize_pci_bus_id(evidence.pci_bus_id)
    if uuid is None or pci is None:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity")
    name = evidence.name if isinstance(evidence.name, str) else ""
    if "RTX PRO 6000" not in name or "Blackwell" not in name:
        raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity")
    for pin in policy.gpus:
        if pin.uuid == uuid and pin.pci_bus_id == pci:
            return pin
    raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity")


def verify_attestation(
    policy: AdmissionPolicy,
    evidence: Optional[AttestationEvidence],
    *,
    challenge_nonce: str,
    gpu_uuid: str,
    now: float,
    attestation_verifier: Optional[AttestationVerifier],
) -> Tuple[str, str]:
    """Return (attestation status, identity level label)."""
    if evidence is None:
        return NOT_RUN, MIN_IDENTITY_LABEL
    if not isinstance(evidence, AttestationEvidence):
        raise AdmissionRefused(ATTESTATION_STALE, "attestation")
    if (
        not _valid_challenge(evidence.nonce)
        or not _valid_challenge(challenge_nonce)
        or not hmac.compare_digest(evidence.nonce, challenge_nonce)
    ):
        raise AdmissionRefused(ATTESTATION_STALE, "attestation")
    if normalize_gpu_uuid(evidence.gpu_uuid) != gpu_uuid:
        raise AdmissionRefused(ATTESTATION_STALE, "attestation")
    if not _is_time(now) or not _is_time(evidence.issued_at):
        raise AdmissionRefused(ATTESTATION_STALE, "attestation")
    age = now - float(evidence.issued_at)
    if age < -CLOCK_SKEW_SECONDS or age > policy.max_attestation_age_seconds:
        raise AdmissionRefused(ATTESTATION_STALE, "attestation")
    if not isinstance(evidence.report, bytes) or not evidence.report or not callable(attestation_verifier):
        raise AdmissionRefused(ATTESTATION_STALE, "attestation")
    try:
        ok = attestation_verifier(evidence.report, challenge_nonce, gpu_uuid)
    except Exception:
        raise AdmissionRefused(ATTESTATION_STALE, "attestation") from None
    if ok is not True:
        raise AdmissionRefused(ATTESTATION_STALE, "attestation")
    return VERIFIED, ATTESTED_IDENTITY_LABEL


# ---------------------------------------------------------------- 2. lease
@dataclass
class LeaseRecord:
    lease_id: str
    owner: str
    gpu_uuid: str
    run_id: str
    controller_id: str
    model_sha256: str
    issued_at: float
    expires_at: float
    heartbeat_at: float
    revoked: bool = False

    def to_json(self) -> Dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "owner": self.owner,
            "gpu_uuid": self.gpu_uuid,
            "run_id": self.run_id,
            "controller_id": self.controller_id,
            "model_sha256": self.model_sha256,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "heartbeat_at": self.heartbeat_at,
            "revoked": self.revoked,
        }

    @classmethod
    def from_json(cls, raw: Any) -> "LeaseRecord":
        if not isinstance(raw, Mapping):
            raise ValueError("lease record")
        record = cls(
            lease_id=raw["lease_id"],
            owner=raw["owner"],
            gpu_uuid=raw["gpu_uuid"],
            run_id=raw["run_id"],
            controller_id=raw["controller_id"],
            model_sha256=raw["model_sha256"],
            issued_at=raw["issued_at"],
            expires_at=raw["expires_at"],
            heartbeat_at=raw["heartbeat_at"],
            revoked=raw["revoked"],
        )
        if (
            not isinstance(record.lease_id, str)
            or not _LEASE_ID.fullmatch(record.lease_id)
            or not isinstance(record.revoked, bool)
            or _safe_token(record.owner) == UNKNOWN
            or _safe_token(record.run_id) == UNKNOWN
            or record.controller_id != CONTROLLER_ID
            or not is_pinned_digest(record.model_sha256)
            or normalize_gpu_uuid(record.gpu_uuid) is None
            or not all(_is_time(t) for t in (record.issued_at, record.expires_at, record.heartbeat_at))
            or not (record.issued_at <= record.heartbeat_at < record.expires_at)
            or record.expires_at - record.heartbeat_at > MAX_LEASE_TTL_SECONDS
        ):
            raise ValueError("lease record")
        return record


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    data = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            pending = memoryview(data)
            while pending:
                written = os.write(fd, pending)
                if written <= 0:
                    raise OSError("incomplete metadata write")
                pending = pending[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(str(tmp), str(path))
    except BaseException:
        with suppress(FileNotFoundError):
            tmp.unlink()
        raise


def _lease_paths(lease_dir: Path, gpu_uuid: str) -> Tuple[Path, Path]:
    uuid = normalize_gpu_uuid(gpu_uuid)
    if uuid is None:
        raise AdmissionRefused(LEASE_UNAVAILABLE, "lease")
    return lease_dir / f"{uuid}.lock", lease_dir / f"{uuid}.lease.json"


def _read_record(path: Path) -> Optional[LeaseRecord]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    return LeaseRecord.from_json(json.loads(raw.decode("utf-8")))


@contextmanager
def _metadata_transaction(record_path: Path):
    """Serialize short record mutations independently of the long-lived GPU lock.

    An operator must be able to revoke while the GPU is held. A single atomic
    rename cannot by itself protect the read-modify-write from a stale renewal.
    Never hold this lock across model work or provider callbacks.
    """
    if fcntl is None:
        raise OSError("lease locking unavailable")
    path = record_path.with_suffix(".mutex")
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)


class HeldLease:
    """A lease this process holds: flock on the lock file + owned record."""

    def __init__(self, manager: "LeaseManager", fd: int, record: LeaseRecord, record_path: Path) -> None:
        self._manager = manager
        self._fd: Optional[int] = fd
        self.record = record
        self._record_path = record_path

    @property
    def lease_id(self) -> str:
        return self.record.lease_id

    @property
    def held(self) -> bool:
        return self._fd is not None

    def check(self) -> LeaseRecord:
        """Re-verify ownership now. Expired, revoked, lost or foreign -> LEASE_EXPIRED."""
        if self._fd is None:
            raise AdmissionRefused(LEASE_EXPIRED, "lease_check")
        try:
            current = _read_record(self._record_path)
        except Exception:
            raise AdmissionRefused(LEASE_EXPIRED, "lease_check") from None
        now = self._manager.clock()
        if (
            current is None
            or not hmac.compare_digest(current.lease_id.encode(), self.record.lease_id.encode())
            or current != self.record
            or current.revoked
            or not _is_time(now)
            or now < current.heartbeat_at
            or now >= current.expires_at
            or now - current.heartbeat_at > self._manager.ttl_seconds
        ):
            raise AdmissionRefused(LEASE_EXPIRED, "lease_check")
        return current

    def heartbeat(self) -> LeaseRecord:
        try:
            with _metadata_transaction(self._record_path):
                current = self.check()
                now = self._manager.clock()
                if not _is_time(now) or not current.heartbeat_at <= now < current.expires_at:
                    raise AdmissionRefused(LEASE_EXPIRED, "lease_check")
                current.heartbeat_at = now
                current.expires_at = now + self._manager.ttl_seconds
                _atomic_write_json(self._record_path, current.to_json())
                self.record = current
                return current
        except OSError:
            raise AdmissionRefused(LEASE_EXPIRED, "lease_check") from None

    def publish(self, receipt: Mapping[str, Any], path: Path) -> None:
        """Check ownership and publish success in one transaction with revocation."""
        try:
            with _metadata_transaction(self._record_path):
                self.check()
                write_receipt(receipt, path)
        except OSError:
            raise AdmissionRefused(LEASE_EXPIRED, "receipt") from None

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            with _metadata_transaction(self._record_path):
                current = _read_record(self._record_path)
                if current is not None and current.lease_id == self.record.lease_id:
                    self._record_path.unlink()
        except Exception:
            pass  # a foreign or malformed record is left for the operator; we still unlock.
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def __enter__(self) -> "HeldLease":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


class LeaseManager:
    """Authoritative per-GPU lease on the host: flock + atomically replaced record."""

    def __init__(
        self,
        lease_dir: Path,
        *,
        ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not _is_int(ttl_seconds) or ttl_seconds <= 0 or ttl_seconds > MAX_LEASE_TTL_SECONDS:
            raise AdmissionRefused(LEASE_UNAVAILABLE, "lease")
        self.lease_dir = Path(lease_dir)
        self.ttl_seconds = ttl_seconds
        self.clock = clock

    def acquire(self, *, gpu_uuid: str, owner: str, run_id: str, model_sha256: str) -> HeldLease:
        if fcntl is None or not self.lease_dir.is_dir():
            raise AdmissionRefused(LEASE_UNAVAILABLE, "lease")
        if _safe_token(owner) == UNKNOWN or _safe_token(run_id) == UNKNOWN or not is_pinned_digest(model_sha256):
            raise AdmissionRefused(LEASE_UNAVAILABLE, "lease")
        lock_path, record_path = _lease_paths(self.lease_dir, gpu_uuid)
        try:
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError:
            raise AdmissionRefused(LEASE_UNAVAILABLE, "lease") from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise AdmissionRefused(LEASE_UNAVAILABLE, "lease") from None
        try:
            with _metadata_transaction(record_path):
                now = self.clock()
                if not _is_time(now):
                    raise AdmissionRefused(LEASE_UNAVAILABLE, "lease")
                try:
                    existing = _read_record(record_path)
                except Exception:
                    # Malformed authority record: fail closed until an operator clears it.
                    raise AdmissionRefused(LEASE_UNAVAILABLE, "lease") from None
                if existing is not None and not existing.revoked and now < existing.expires_at:
                    raise AdmissionRefused(LEASE_UNAVAILABLE, "lease")
                record = LeaseRecord(
                    lease_id="lease-" + secrets.token_hex(16),
                    owner=owner,
                    gpu_uuid=normalize_gpu_uuid(gpu_uuid) or UNKNOWN,
                    run_id=run_id,
                    controller_id=CONTROLLER_ID,
                    model_sha256=model_sha256,
                    issued_at=now,
                    expires_at=now + self.ttl_seconds,
                    heartbeat_at=now,
                    revoked=False,
                )
                _atomic_write_json(record_path, record.to_json())
        except AdmissionRefused:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            raise
        except Exception:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            raise AdmissionRefused(LEASE_UNAVAILABLE, "lease") from None
        return HeldLease(self, fd, record, record_path)

    def revoke(self, *, gpu_uuid: str, lease_id: str) -> bool:
        """Operator revocation: mark the current record revoked (holder sees LEASE_EXPIRED)."""
        _, record_path = _lease_paths(self.lease_dir, gpu_uuid)
        try:
            with _metadata_transaction(record_path):
                current = _read_record(record_path)
                if current is None or current.lease_id != lease_id:
                    return False
                current.revoked = True
                _atomic_write_json(record_path, current.to_json())
                return True
        except Exception:
            return False


# ---------------------------------------------------------------- 3. model pin
@dataclass(frozen=True)
class VerifiedModel:
    path: Path
    sha256: str
    size_bytes: int
    identity: Tuple[int, int, int, int]  # st_dev, st_ino, st_size, st_mtime_ns


def _file_identity(st: os.stat_result) -> Tuple[int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def verify_model_file(
    policy: AdmissionPolicy, model_path: Any, *, observed_manifest_sha256: Any
) -> VerifiedModel:
    """Hash the exact file about to be loaded; size and both digests must match the pin."""
    pin = policy.model
    if not is_pinned_digest(pin.weights_sha256) or not is_pinned_digest(pin.manifest_sha256):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
    if not is_pinned_digest(observed_manifest_sha256) or not _digest_eq(
        observed_manifest_sha256, pin.manifest_sha256
    ):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
    if not isinstance(model_path, (str, Path)) or not str(model_path):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
    path = Path(model_path)
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != pin.size_bytes:
            raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 8 * 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
        after = os.fstat(fd)
    except AdmissionRefused:
        raise
    except OSError:
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest") from None
    finally:
        os.close(fd)
    actual = digest.hexdigest()
    if total != pin.size_bytes or _file_identity(after) != _file_identity(st) or not _digest_eq(
        actual, pin.weights_sha256
    ):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
    return VerifiedModel(path=path, sha256=actual, size_bytes=total, identity=_file_identity(st))


def reverify_model_identity(verified: VerifiedModel) -> None:
    """After load: the path must still be the very file that was hashed."""
    try:
        st = os.stat(str(verified.path), follow_symlinks=False)
    except OSError:
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest") from None
    if _file_identity(st) != verified.identity:
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")


def verify_endpoint_model(policy: AdmissionPolicy, served: Any) -> str:
    """Endpoint lane: the server must prove the exact served digest, not a name/tag."""
    if not isinstance(served, Mapping):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
    weights = served.get("sha256")
    manifest = served.get("manifest_sha256")
    size = served.get("size_bytes")
    if (
        not is_pinned_digest(weights)
        or not is_pinned_digest(manifest)
        or not _digest_eq(weights, policy.model.weights_sha256)
        or not _digest_eq(manifest, policy.model.manifest_sha256)
        or not _is_int(size)
        or size != policy.model.size_bytes
    ):
        raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
    return weights


# ---------------------------------------------------------------- 4. residency
@dataclass(frozen=True)
class ComputeProcess:
    pid: int
    gpu_uuid: str
    used_memory_bytes: Optional[int]


@dataclass(frozen=True)
class ResidencyEvidence:
    gpu_uuid: str
    pid: int
    n_gpu_layers: Any
    offloaded_layers: Any
    total_layers: Any
    processes: Tuple[ComputeProcess, ...]
    measured_at: Any


@dataclass(frozen=True)
class ResidencyMeasurement:
    gpu_uuid: str
    pid: int
    vram_used_bytes: int
    measured_at: float
    n_gpu_layers: int
    total_layers: int


def verify_residency(
    policy: AdmissionPolicy,
    evidence: Any,
    *,
    pinned_gpu_uuid: str,
    expected_pid: int,
    now: float,
) -> ResidencyMeasurement:
    code = GPU_RESIDENCY_UNPROVEN
    if not isinstance(evidence, ResidencyEvidence):
        raise AdmissionRefused(code, "gpu_residency")
    layers = policy.model.total_layers
    if (
        not _is_int(evidence.total_layers)
        or evidence.total_layers != layers
        or not _is_int(evidence.n_gpu_layers)
        or evidence.n_gpu_layers != layers
        or not _is_int(evidence.offloaded_layers)
        or evidence.offloaded_layers != layers
    ):
        raise AdmissionRefused(code, "gpu_residency")
    if normalize_gpu_uuid(evidence.gpu_uuid) != pinned_gpu_uuid:
        raise AdmissionRefused(code, "gpu_residency")
    if not _is_int(expected_pid) or expected_pid <= 0 or not _is_int(evidence.pid) or evidence.pid != expected_pid:
        raise AdmissionRefused(code, "gpu_residency")
    if not _is_time(now) or not _is_time(evidence.measured_at):
        raise AdmissionRefused(code, "gpu_residency")
    age = now - float(evidence.measured_at)
    if age < -CLOCK_SKEW_SECONDS or age > policy.max_measurement_age_seconds:
        raise AdmissionRefused(code, "gpu_residency")
    if not isinstance(evidence.processes, (tuple, list)):
        raise AdmissionRefused(code, "gpu_residency")
    used: Optional[int] = None
    for proc in evidence.processes:
        if not isinstance(proc, ComputeProcess) or not _is_int(proc.pid) or proc.pid <= 0:
            raise AdmissionRefused(code, "gpu_residency")
        if proc.pid == expected_pid and normalize_gpu_uuid(proc.gpu_uuid) == pinned_gpu_uuid:
            if not _is_int(proc.used_memory_bytes) or proc.used_memory_bytes <= 0:
                raise AdmissionRefused(code, "gpu_residency")
            used = proc.used_memory_bytes + (used or 0)
    if used is None:
        raise AdmissionRefused(code, "gpu_residency")
    cap = min(policy.vram_cap_bytes, VRAM_CAP_BYTES)
    if used > cap:
        raise AdmissionRefused(VRAM_CAP_EXCEEDED, "vram_cap")
    return ResidencyMeasurement(
        gpu_uuid=pinned_gpu_uuid,
        pid=expected_pid,
        vram_used_bytes=used,
        measured_at=float(evidence.measured_at),
        n_gpu_layers=evidence.n_gpu_layers,
        total_layers=evidence.total_layers,
    )


Runner = Callable[[Sequence[str]], str]


def _default_runner(argv: Sequence[str]) -> str:
    completed = subprocess.run(
        list(argv), check=True, capture_output=True, text=True, timeout=15
    )
    return completed.stdout


class NvidiaSmiProbe:
    """Read GPU identity and compute processes from nvidia-smi (NVML-backed).

    Fixed argv only; output is parsed strictly. Any failure is a refusal.
    """

    GPU_QUERY = ("nvidia-smi", "--query-gpu=uuid,pci.bus_id,name", "--format=csv,noheader,nounits")
    APPS_QUERY = (
        "nvidia-smi",
        "--query-compute-apps=pid,gpu_uuid,used_memory",
        "--format=csv,noheader,nounits",
    )

    def __init__(self, runner: Optional[Runner] = None, clock: Callable[[], float] = time.time) -> None:
        self._runner = runner or _default_runner
        self._clock = clock

    def gpu_identities(self) -> Tuple[GpuIdentityEvidence, ...]:
        try:
            text = self._runner(self.GPU_QUERY)
        except Exception:
            raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity") from None
        rows: List[GpuIdentityEvidence] = []
        for line in str(text).splitlines():
            if not line.strip():
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) != 3:
                raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity")
            rows.append(GpuIdentityEvidence(source="nvidia-smi", uuid=parts[0], pci_bus_id=parts[1], name=parts[2]))
        if not rows:
            raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "gpu_identity")
        return tuple(rows)

    def compute_processes(self) -> Tuple[Tuple[ComputeProcess, ...], float]:
        try:
            text = self._runner(self.APPS_QUERY)
        except Exception:
            raise AdmissionRefused(GPU_RESIDENCY_UNPROVEN, "gpu_residency") from None
        measured_at = self._clock()
        procs: List[ComputeProcess] = []
        for line in str(text).splitlines():
            if not line.strip():
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) != 3 or not parts[0].isdigit():
                raise AdmissionRefused(GPU_RESIDENCY_UNPROVEN, "gpu_residency")
            used: Optional[int] = None
            if parts[2].isdigit():
                used = int(parts[2]) * 1024 * 1024  # nvidia-smi reports MiB
            procs.append(ComputeProcess(pid=int(parts[0]), gpu_uuid=parts[1], used_memory_bytes=used))
        return tuple(procs), measured_at


# ---------------------------------------------------------------- 5. receipts
def _clean_checks(checks: Mapping[str, str]) -> Dict[str, str]:
    allowed = {PASS, FAIL, NOT_RUN, UNKNOWN}
    return {name: (checks.get(name) if checks.get(name) in allowed else UNKNOWN) for name in CHECK_ORDER}


def _clean_facts(facts: Mapping[str, Any]) -> Dict[str, Any]:
    """Whitelist + format-validate every fact; anything else becomes UNKNOWN."""
    out: Dict[str, Any] = {}

    def hexfact(key: str) -> None:
        value = facts.get(key)
        out[key] = value if is_pinned_digest(value) else UNKNOWN

    def intfact(key: str) -> None:
        value = facts.get(key)
        out[key] = value if _is_int(value) and value >= 0 else UNKNOWN

    hexfact("host_key_sha256_fingerprint")
    out["gpu_uuid"] = normalize_gpu_uuid(facts.get("gpu_uuid")) or UNKNOWN
    out["pci_bus_id"] = normalize_pci_bus_id(facts.get("pci_bus_id")) or UNKNOWN
    att = facts.get("attestation")
    out["attestation"] = att if att in (VERIFIED, NOT_RUN, FAIL) else UNKNOWN
    level = facts.get("identity_level")
    out["identity_level"] = level if level in (MIN_IDENTITY_LABEL, ATTESTED_IDENTITY_LABEL) else UNKNOWN
    lease_id = facts.get("lease_id")
    out["lease_id"] = lease_id if isinstance(lease_id, str) and _LEASE_ID.fullmatch(lease_id) else UNKNOWN
    out["lease_expires_at"] = _iso(facts.get("lease_expires_at"))
    hexfact("model_sha256")
    hexfact("manifest_sha256")
    intfact("model_size_bytes")
    out["model_label"] = _safe_token(facts.get("model_label"))
    verifier_id = facts.get("host_verifier_id")
    out["host_verifier_id"] = (
        verifier_id if verifier_id in (HOST_VERIFIER_ID, HOST_VERIFIER_INJECTED, HOST_VERIFIER_NONE) else UNKNOWN
    )
    lane = facts.get("model_lane")
    out["model_lane"] = lane if lane in ("local_gguf", "endpoint") else UNKNOWN
    intfact("n_gpu_layers")
    intfact("total_layers")
    intfact("vram_used_bytes")
    cap = facts.get("vram_cap_bytes")
    out["vram_cap_bytes"] = cap if _is_int(cap) and 0 < cap <= VRAM_CAP_BYTES else VRAM_CAP_BYTES
    out["vram_measured_at"] = _iso(facts.get("vram_measured_at"))
    return out


def build_receipt(
    *,
    decision: str,
    run_id: Any,
    checks: Mapping[str, str],
    facts: Mapping[str, Any],
    reason_code: Optional[str] = None,
    stage: Optional[str] = None,
    now: float,
) -> Dict[str, Any]:
    """Build a sanitized receipt. ADMIT only if every check passed in one lease/run."""
    clean_checks = _clean_checks(checks)
    clean_facts = _clean_facts(facts)
    if decision == ADMIT:
        for name in CHECK_ORDER:
            ok = clean_checks[name] == PASS or (name == "attestation" and clean_checks[name] == NOT_RUN)
            if not ok:
                raise AdmissionRefused(CHECK_CODES[name], "receipt")
        if clean_facts["lease_id"] == UNKNOWN or _safe_token(run_id) == UNKNOWN:
            raise AdmissionRefused(LEASE_EXPIRED, "receipt")
        if clean_facts["vram_used_bytes"] == UNKNOWN or clean_facts["vram_measured_at"] == UNKNOWN:
            raise AdmissionRefused(GPU_RESIDENCY_UNPROVEN, "receipt")
        if clean_facts["model_sha256"] == UNKNOWN:
            raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "receipt")
        code: Optional[str] = None
    else:
        decision = REFUSE
        code = reason_code if reason_code in REASON_CODES else HOST_IDENTITY_UNVERIFIED
    return {
        "schema": SCHEMA,
        "controller_id": CONTROLLER_ID,
        "decision": decision,
        "admitted": decision == ADMIT,
        "reason_code": code,
        "reason_detail": REASON_DETAIL[code] if code else None,
        "stage": _safe_token(stage) if code else None,
        "run_id": _safe_token(run_id),
        "recorded_at": _iso(now),
        "checks": clean_checks,
        "facts": clean_facts,
        "authority": "NONE",
        "live_review_hold": True,
    }


def write_receipt(receipt: Mapping[str, Any], path: Path) -> None:
    _atomic_write_json(Path(path), receipt)


# ---------------------------------------------------------------- controller
@dataclass
class AdmissionResult:
    decision: str
    exit_code: int
    receipt: Dict[str, Any]
    output: Any = None
    reason_code: Optional[str] = None


@dataclass
class RunRequest:
    run_id: str
    owner: str
    collect_identity: Callable[[str], IdentityBundle]
    load_model: Callable[..., Any]
    collect_residency: Callable[[Any], ResidencyEvidence]
    generate: Callable[[Any], Any]
    model_path: Any = None
    observed_manifest_sha256: Any = None
    endpoint_evidence: Any = None
    expected_pid: Optional[int] = None
    unload: Optional[Callable[[Any], None]] = None
    receipt_path: Optional[Path] = None
    extra: Dict[str, Any] = field(default_factory=dict)


# Unexpected errors in a stage map to that stage's fixed code (never free text).
_STAGE_DEFAULT_CODE = {
    "identity": HOST_IDENTITY_UNVERIFIED,
    "lease": LEASE_UNAVAILABLE,
    "model_digest": MODEL_DIGEST_MISMATCH,
    "load": GPU_RESIDENCY_UNPROVEN,
    "gpu_residency": GPU_RESIDENCY_UNPROVEN,
    "generation": GPU_RESIDENCY_UNPROVEN,
    "receipt": LEASE_EXPIRED,
}


class BlackwellAdmissionController:
    """Runs one admitted generation or refuses, fail closed, in a single lease."""

    def __init__(
        self,
        policy: AdmissionPolicy,
        *,
        lease_manager: LeaseManager,
        host_signature_verifier: Any = _USE_PINNED_ED25519,
        allow_unreviewed_host_verifier: bool = False,
        attestation_verifier: Optional[AttestationVerifier] = None,
        clock: Callable[[], float] = time.time,
        nonce_factory: Callable[[], str] = lambda: secrets.token_hex(32),
    ) -> None:
        if not isinstance(policy, AdmissionPolicy):
            raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "policy")
        self.policy = policy
        self.leases = lease_manager
        if host_signature_verifier is _USE_PINNED_ED25519:
            self.host_signature_verifier: Any = Ed25519PinnedHostVerifier(policy)
            self.host_verifier_id = HOST_VERIFIER_ID
        elif host_signature_verifier is None:
            self.host_signature_verifier = None
            self.host_verifier_id = HOST_VERIFIER_NONE
        else:
            # A caller-injected verifier is unreviewed code standing in for the pinned
            # Ed25519 check. Default/live construction refuses it; only an explicit
            # boolean True opt-in (synthetic tests) is accepted, and receipts label it.
            if allow_unreviewed_host_verifier is not True:
                raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
            self.host_signature_verifier = host_signature_verifier
            self.host_verifier_id = HOST_VERIFIER_INJECTED
        self.attestation_verifier = attestation_verifier
        self.clock = clock
        self.nonce_factory = nonce_factory

    def run(self, request: RunRequest) -> AdmissionResult:
        checks: Dict[str, str] = {name: NOT_RUN for name in CHECK_ORDER}
        facts: Dict[str, Any] = {
            "model_label": self.policy.model.label,
            "attestation": UNKNOWN,
            "host_verifier_id": self.host_verifier_id,
        }
        lease: Optional[HeldLease] = None
        handle: Any = None
        loaded = False
        stage = "identity"
        current_check = "host_identity"
        try:
            # 1. identity -------------------------------------------------
            facts["vram_cap_bytes"] = self.policy.vram_cap_bytes
            nonce = self.nonce_factory()
            if not _valid_challenge(nonce):
                raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
            bundle = request.collect_identity(nonce)
            if not isinstance(bundle, IdentityBundle):
                raise AdmissionRefused(HOST_IDENTITY_UNVERIFIED, "host_identity")
            facts["host_key_sha256_fingerprint"] = verify_host_identity(
                self.policy,
                bundle.host,
                challenge_nonce=nonce,
                signature_verifier=self.host_signature_verifier,
            )
            checks["host_identity"] = PASS
            current_check = "gpu_identity"
            gpu = verify_gpu_identity(self.policy, bundle.gpu)
            facts["gpu_uuid"], facts["pci_bus_id"] = gpu.uuid, gpu.pci_bus_id
            checks["gpu_identity"] = PASS
            current_check = "attestation"
            status, level = verify_attestation(
                self.policy,
                bundle.attestation,
                challenge_nonce=nonce,
                gpu_uuid=gpu.uuid,
                now=self.clock(),
                attestation_verifier=self.attestation_verifier,
            )
            facts["attestation"], facts["identity_level"] = status, level
            checks["attestation"] = PASS if status == VERIFIED else NOT_RUN

            # 2. lease ----------------------------------------------------
            stage, current_check = "lease", "lease"
            if self.leases.ttl_seconds > self.policy.lease_ttl_seconds:
                raise AdmissionRefused(LEASE_UNAVAILABLE, "lease")
            lease = self.leases.acquire(
                gpu_uuid=gpu.uuid,
                owner=request.owner,
                run_id=request.run_id,
                model_sha256=self.policy.model.weights_sha256,
            )
            facts["lease_id"] = lease.lease_id
            checks["lease"] = PASS

            # 3. model digest, immediately before load ---------------------
            stage, current_check = "model_digest", "model_digest"
            verified: Optional[VerifiedModel] = None
            if request.endpoint_evidence is not None and request.model_path is None:
                facts["model_lane"] = "endpoint"
                facts["model_sha256"] = verify_endpoint_model(self.policy, request.endpoint_evidence)
                facts["manifest_sha256"] = self.policy.model.manifest_sha256
                facts["model_size_bytes"] = self.policy.model.size_bytes
            elif request.model_path is not None and request.endpoint_evidence is None:
                facts["model_lane"] = "local_gguf"
                lease.check()
                verified = verify_model_file(
                    self.policy,
                    request.model_path,
                    observed_manifest_sha256=request.observed_manifest_sha256,
                )
                facts["model_sha256"] = verified.sha256
                facts["manifest_sha256"] = self.policy.model.manifest_sha256
                facts["model_size_bytes"] = verified.size_bytes
            else:
                raise AdmissionRefused(MODEL_DIGEST_MISMATCH, "model_digest")
            checks["model_digest"] = PASS

            # 4. load + residency + cap ------------------------------------
            stage, current_check = "load", "gpu_residency"
            load_target = verified.path if verified is not None else None
            # A large model digest can outlive the lease. Never load after expiry.
            lease.check()
            handle = request.load_model(load_target, n_gpu_layers=self.policy.model.total_layers)
            loaded = True
            if verified is not None:
                stage, current_check = "model_digest", "model_digest"
                checks["model_digest"] = NOT_RUN
                reverify_model_identity(verified)
                checks["model_digest"] = PASS
            stage, current_check = "gpu_residency", "gpu_residency"
            lease.heartbeat()
            evidence = request.collect_residency(handle)
            pid = request.expected_pid if request.expected_pid is not None else os.getpid()
            try:
                measurement = verify_residency(
                    self.policy,
                    evidence,
                    pinned_gpu_uuid=gpu.uuid,
                    expected_pid=pid,
                    now=self.clock(),
                )
            except AdmissionRefused as exc:
                if exc.code == VRAM_CAP_EXCEEDED:
                    checks["gpu_residency"] = PASS
                    current_check = "vram_cap"
                    facts["vram_used_bytes"] = _residency_used(evidence, gpu.uuid, pid)
                    facts["vram_measured_at"] = getattr(evidence, "measured_at", None)
                elif exc.code == LEASE_EXPIRED:
                    current_check = "lease_before_generation"
                raise
            facts.update(
                n_gpu_layers=measurement.n_gpu_layers,
                total_layers=measurement.total_layers,
                vram_used_bytes=measurement.vram_used_bytes,
                vram_measured_at=measurement.measured_at,
            )
            checks["gpu_residency"] = PASS
            checks["vram_cap"] = PASS

            # 5. generation under a re-checked lease ------------------------
            stage, current_check = "generation", "lease_before_generation"
            lease.check()
            checks["lease_before_generation"] = PASS
            current_check = "gpu_residency"
            output = request.generate(handle)
            if request.unload is not None:
                # A failed cleanup must prevent successful output and publication.
                loaded = False
                request.unload(handle)

            # receipt under a re-checked lease ------------------------------
            stage, current_check = "receipt", "lease_before_receipt"
            record = lease.check()
            checks["lease_before_receipt"] = PASS
            facts["lease_expires_at"] = record.expires_at
            receipt = build_receipt(
                decision=ADMIT,
                run_id=request.run_id,
                checks=checks,
                facts=facts,
                now=self.clock(),
            )
            if request.receipt_path is not None:
                lease.publish(receipt, request.receipt_path)
            return AdmissionResult(decision=ADMIT, exit_code=EXIT_ADMIT, receipt=receipt, output=output)
        except AdmissionRefused as exc:
            if exc.code == LEASE_EXPIRED and current_check not in ("lease_before_generation", "lease_before_receipt"):
                current_check = "lease_before_generation"
            return self._refuse(request, checks, facts, exc.code, exc.stage, current_check)
        except Exception:
            code = _STAGE_DEFAULT_CODE.get(stage, HOST_IDENTITY_UNVERIFIED)
            return self._refuse(request, checks, facts, code, stage, current_check)
        finally:
            if loaded and request.unload is not None:
                # Only the already-refused path remains. Preserve the primary
                # fixed refusal code and always release the lease.
                with suppress(Exception):
                    request.unload(handle)
            if lease is not None:
                lease.release()

    def _refuse(
        self,
        request: RunRequest,
        checks: Dict[str, str],
        facts: Dict[str, Any],
        code: str,
        stage: str,
        current_check: str,
    ) -> AdmissionResult:
        if current_check in checks:
            checks[current_check] = FAIL
        if code == ATTESTATION_STALE:
            facts["attestation"] = FAIL
        receipt = build_receipt(
            decision=REFUSE,
            run_id=request.run_id,
            checks=checks,
            facts=facts,
            reason_code=code,
            stage=stage,
            now=self.clock(),
        )
        if request.receipt_path is not None:
            try:
                write_receipt(receipt, request.receipt_path)
            except OSError:
                # Report the failed persistence to the caller without leaking a path.
                receipt["receipt_write_failed"] = True
        return AdmissionResult(
            decision=REFUSE, exit_code=EXIT_REFUSE, receipt=receipt, output=None, reason_code=receipt["reason_code"]
        )


def _residency_used(evidence: Any, gpu_uuid: str, pid: int) -> Any:
    total = 0
    for proc in getattr(evidence, "processes", ()) or ():
        if (
            isinstance(proc, ComputeProcess)
            and proc.pid == pid
            and normalize_gpu_uuid(proc.gpu_uuid) == gpu_uuid
            and _is_int(proc.used_memory_bytes)
        ):
            total += proc.used_memory_bytes
    return total if total > 0 else UNKNOWN


# ---------------------------------------------------------------- CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a Blackwell admission policy. Never admits a live run by itself."
    )
    parser.add_argument("--policy", required=True, type=Path)
    args = parser.parse_args(argv)
    now = time.time()
    try:
        policy = load_policy(args.policy)
    except AdmissionRefused as exc:
        receipt = build_receipt(
            decision=REFUSE, run_id="policy-check", checks={}, facts={}, reason_code=exc.code, stage=exc.stage, now=now
        )
        print(json.dumps(receipt, sort_keys=True))
        return EXIT_REFUSE
    print(
        json.dumps(
            {
                "schema": POLICY_SCHEMA,
                "policy_valid": True,
                "gpus_pinned": len(policy.gpus),
                "host_keys_pinned": len(policy.host_key_fingerprints),
                "model_sha256": policy.model.weights_sha256,
                "vram_cap_bytes": policy.vram_cap_bytes,
                "live_review_hold": True,
            },
            sort_keys=True,
        )
    )
    return EXIT_ADMIT


if __name__ == "__main__":
    sys.exit(main())
