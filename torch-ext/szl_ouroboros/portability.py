# SPDX-License-Identifier: Apache-2.0
# © 2026 SZL Holdings · Stephen P. Lutar · ORCID 0009-0001-0110-4173
"""FA4/TK-style portability reference + signed benchmark receipts (absorb).

============================ HONEST SCOPE BOX ============================
Absorbs, at source-contract level only, the portability doctrine of the
per-repo leader row (FlashAttention-4, arXiv 2603.05451: portability via
explicit, MEASURED capability declarations rather than hand-tuned
assumptions). The estate absorb action is a portability REFERENCE plus
SIGNED benchmark receipts and — per the row contract — never
speed-as-correctness.

Adapted to this repository: the "engine" of Muyu is the loop-tax kernel
itself. A portability receipt records PARITY of the same provider-attempt
bundle replayed by a candidate kernel against the reference kernel, over
the MEASURED/DERIVED loop-tax split (modelMs, peakAttemptMs,
serializationTaxMs, deadHopMs, overheadMs, wallMs, steps, maxBudget,
withinBudget, exit, servedHopIndex). The verdict binds to exact trace
equality; timing, if supplied, is recorded with status REPORTED and can
never substitute for or alter a verdict.

Design boundaries (honest, fail-closed):
- ``probe_engines()`` MEASURES engine availability: the Python reference is
  probed by actually building a canary trace; the TypeScript twin is
  honestly reported not-measurable from inside this package and is never
  guessed available.
- ``probe_machine()`` MEASURES what is measurable (cpu from the platform,
  ram via psutil when importable) and reports UNAVAILABLE for the rest —
  an unmeasured value is never invented.
- ``sign_portability_receipt`` re-computes the reference trace IN-PACKAGE
  via ``build_loop_trace`` (byte-identical replay is enforced at signing,
  not assumed), structurally validates the caller-supplied candidate trace,
  computes the parity verdict itself (PASS requires exact loop-tax field
  equality; any mismatch is an honest FAIL that is always allowed), and
  chains the receipt on prev_hash with a canonical-JSON sha256 whole-record
  hash anchored at a genesis of 64 zeros.
- ``verify_receipts`` re-verifies a chain fail-closed on any host, without
  live probes.
- ``strict_load_receipts`` refuses duplicate JSON keys and NaN/Infinity
  on read.

This module touches no existing behavior: no network calls, no writes
(callers append receipts themselves). NOT a trained model; no weights; no
API burn.
=========================================================================
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
from typing import Any, Dict, List, Optional, Sequence, Tuple

from szl_ouroboros import LOOP_EXITS, build_loop_trace

PORTABILITY_SCHEMA = "szl.szl-ouroboros.portability/v1"
RECEIPT_SCHEMA = "szl.szl-ouroboros.portability-receipt/v1"

PROBE_STATUS = "MEASURED"
TIMING_STATUS = "REPORTED"
UNAVAILABLE = "UNAVAILABLE"
GENESIS = "0" * 64

ENGINES = ("python-reference", "typescript-reference")
REFERENCE_ENGINE = "python-reference"
VERDICTS = ("PASS", "FAIL")

# The loop-tax fields a candidate kernel must report for parity. wallMs
# and overheadMs may be None (honest UNAVAILABLE when the run wall was not
# measured); everything else is a finite nonnegative number, and
# withinBudget is a real boolean.
TRACE_KEYS = (
    "modelMs",
    "peakAttemptMs",
    "serializationTaxMs",
    "deadHopMs",
    "overheadMs",
    "wallMs",
    "steps",
    "maxBudget",
    "withinBudget",
    "exit",
    "servedHopIndex",
)
TRACE_PARITY_KEYS = ("reference_trace", "candidate_trace", "verdict")
TIMING_KEYS = ("wall_ms",)
MACHINE_KEYS = ("cpu", "gpu", "ram_gb")
RECEIPT_KEYS = (
    "schema",
    "prev_hash",
    "measured_at",
    "machine",
    "engines_profile",
    "reference_engine",
    "candidate_engine",
    "bundle_sha256",
    "trace_parity",
    "status",
    "hash",
)
# timing / timing_status are optional; when present both must be.

CANARY_ATTEMPTS = (
    {"provider": "sovereign", "model": "own-metal", "ok": False, "latency_ms": 220, "node": "tower"},
    {"provider": "sovereign", "model": "own-metal", "ok": True, "latency_ms": 900, "node": "laptop"},
)
CANARY_WALL_MS = 1300.0


def canonical_sha256(record: dict) -> str:
    """Canonical-JSON sha256 over the exact record (house idiom)."""
    canonical = json.dumps(
        record,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _canary_bundle() -> Dict[str, Any]:
    return {
        "attempts": [dict(attempt) for attempt in CANARY_ATTEMPTS],
        "wall_ms": CANARY_WALL_MS,
    }


def bundle_sha256(bundle: object) -> str:
    """MEASURED sha256 over the supplied bundle bytes (canonical JSON)."""
    if not isinstance(bundle, dict):
        raise ValueError("bundle must be a dict of attempts + wall_ms")
    return canonical_sha256(bundle)


def probe_engines() -> Dict[str, Any]:
    """MEASURED engine availability profile.

    The Python reference is probed by actually building the canary trace;
    an engine is never guessed available. The TypeScript twin is honestly
    not measurable from inside this package, so it reports
    ``configured: False`` measured from this seat — never an invention.
    """
    python_configured = False
    try:
        build_loop_trace(CANARY_ATTEMPTS, wall_ms=CANARY_WALL_MS, exit="converged", max_budget=4)
    except Exception:
        # The in-package kernel failed its self-check: report the honest
        # measured False, never a guess.
        python_configured = False
    else:
        python_configured = True
    return {
        "schema": PORTABILITY_SCHEMA,
        "status": PROBE_STATUS,
        "engines": {
            "python-reference": {"configured": python_configured},
            "typescript-reference": {"configured": False},
        },
    }


def probe_machine() -> Dict[str, Any]:
    """MEASURED machine profile; unmeasurable values report UNAVAILABLE."""
    cpu = platform.processor() or platform.machine() or ""
    machine = {
        "cpu": cpu if cpu else UNAVAILABLE,
        "gpu": UNAVAILABLE,  # no honest GPU probe exists in this package
        "ram_gb": UNAVAILABLE,
    }
    try:
        import psutil
    except ImportError:
        # psutil not installed: UNAVAILABLE is the honest measured answer.
        machine["ram_gb"] = UNAVAILABLE
    else:
        try:
            machine["ram_gb"] = round(psutil.virtual_memory().total / (1024 ** 3), 1)
        except Exception:
            # Measurement failed (permissions, partial /proc): report the
            # honest UNAVAILABLE value, never an invented number.
            machine["ram_gb"] = UNAVAILABLE
    return machine


def _validate_measured_at(value: object) -> None:
    if not isinstance(value, str) or not (value.endswith("Z") and "T" in value):
        raise ValueError(
            f"measured_at must be a UTC ISO-8601 string ending in Z, got {value!r}"
        )


def _validate_hex64(value: object, label: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise ValueError(f"{label} must be a 64-hex digest")


def _validate_machine(machine: object) -> None:
    if not isinstance(machine, dict):
        raise ValueError("machine must be a dict")
    unknown = sorted(set(machine) - set(MACHINE_KEYS))
    missing = sorted(set(MACHINE_KEYS) - set(machine))
    if missing:
        raise ValueError(f"machine missing required keys: {missing}")
    if unknown:
        raise ValueError(f"machine carries unknown keys: {unknown}")
    for key in ("cpu", "gpu"):
        if not isinstance(machine[key], str) or not machine[key]:
            raise ValueError(
                f"machine field {key!r} must be a non-empty string (or {UNAVAILABLE!r})"
            )
    ram = machine["ram_gb"]
    if isinstance(ram, str):
        if ram != UNAVAILABLE:
            raise ValueError(
                f"machine ram_gb must be a number or {UNAVAILABLE!r}"
            )
    elif isinstance(ram, bool) or not isinstance(ram, (int, float)):
        raise ValueError(f"machine ram_gb must be a number or {UNAVAILABLE!r}")
    elif not math.isfinite(ram) or ram < 0:
        raise ValueError("machine ram_gb must be finite and >= 0")


def _validate_engine_names(reference_engine: object, candidate_engine: object) -> None:
    if not isinstance(reference_engine, str) or reference_engine not in ENGINES:
        raise ValueError(
            f"reference_engine must be one of {ENGINES}, got {reference_engine!r}"
        )
    if not isinstance(candidate_engine, str) or candidate_engine not in ENGINES:
        raise ValueError(
            f"candidate_engine must be one of {ENGINES}, got {candidate_engine!r}"
        )


def _validate_trace_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite, nonnegative number")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be a finite, nonnegative number")
    return float(value)


def canonical_trace(trace: object, label: str) -> Dict[str, Any]:
    """Validate a loop-tax trace record structurally; return its canonical form.

    Fail-closed: exact key set, a known exit, real booleans for
    withinBudget (never 0/1 ints), finite nonnegative durations, integer
    steps/maxBudget, servedHopIndex an integer index or None, and
    wallMs/overheadMs a number or exactly None (the kernel's honest
    UNAVAILABLE when the wall was not measured — never guessed).
    """
    if not isinstance(trace, dict):
        raise ValueError(f"{label} must be a dict")
    unknown = sorted(set(trace) - set(TRACE_KEYS))
    missing = sorted(set(TRACE_KEYS) - set(trace))
    if missing:
        raise ValueError(f"{label} missing required keys: {missing}")
    if unknown:
        raise ValueError(f"{label} carries unknown keys: {unknown}")
    if trace["exit"] not in LOOP_EXITS:
        raise ValueError(
            f"{label} exit must be one of {LOOP_EXITS}, got {trace['exit']!r}"
        )
    if not isinstance(trace["withinBudget"], bool):
        raise ValueError(f"{label} withinBudget must be a boolean")
    clean: Dict[str, Any] = {"exit": trace["exit"], "withinBudget": trace["withinBudget"]}
    for key in ("modelMs", "peakAttemptMs", "serializationTaxMs", "deadHopMs"):
        clean[key] = _validate_trace_number(trace[key], f"{label} {key}")
    for key in ("steps", "maxBudget"):
        value = trace[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{label} {key} must be a nonnegative integer")
        clean[key] = value
    for key in ("wallMs", "overheadMs"):
        value = trace[key]
        if value is None:
            clean[key] = None  # honest UNAVAILABLE, never invented
        else:
            clean[key] = _validate_trace_number(value, f"{label} {key}")
    served = trace["servedHopIndex"]
    if served is None:
        clean["servedHopIndex"] = None
    elif isinstance(served, bool) or not isinstance(served, int) or served < 0:
        raise ValueError(f"{label} servedHopIndex must be a nonnegative integer or None")
    else:
        clean["servedHopIndex"] = served
    if clean["wallMs"] is None and clean["overheadMs"] is not None:
        raise ValueError(
            f"{label} overheadMs without wallMs is a contradiction "
            f"(overhead is DERIVED from the wall)"
        )
    return clean


def trace_to_record(result: dict) -> Dict[str, Any]:
    """Canonical loop-tax trace record from a ``build_loop_trace`` result."""
    return canonical_trace(
        {
            "modelMs": result["modelMs"],
            "peakAttemptMs": result["peakAttemptMs"],
            "serializationTaxMs": result["serializationTaxMs"],
            "deadHopMs": result["deadHopMs"],
            "overheadMs": result["overheadMs"],
            "wallMs": result["wallMs"],
            "steps": result["steps"],
            "maxBudget": result["maxBudget"],
            "withinBudget": result["withinBudget"],
            "exit": result["exit"],
            "servedHopIndex": result["servedHopIndex"],
        },
        "trace result",
    )


def _validate_trace_parity(trace_parity: object) -> Dict[str, Any]:
    if not isinstance(trace_parity, dict):
        raise ValueError("trace_parity must be a dict")
    unknown = sorted(set(trace_parity) - set(TRACE_PARITY_KEYS))
    missing = sorted(set(TRACE_PARITY_KEYS) - set(trace_parity))
    if missing:
        raise ValueError(
            f"trace_parity missing required keys: {missing} "
            f"(timing can never substitute for trace parity)"
        )
    if unknown:
        raise ValueError(f"trace_parity carries unknown keys: {unknown}")
    reference = canonical_trace(trace_parity["reference_trace"], "reference_trace")
    candidate = canonical_trace(trace_parity["candidate_trace"], "candidate_trace")
    verdict = trace_parity["verdict"]
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    computed = "PASS" if reference == candidate else "FAIL"
    if verdict != computed:
        raise ValueError(
            f"refusing verdict {verdict!r}: the recorded traces compute to {computed!r} "
            f"(no manufactured green, no concealed failure)"
        )
    return {
        "reference_trace": reference,
        "candidate_trace": candidate,
        "verdict": verdict,
    }


def _validate_timing(timing: object) -> Dict[str, Any]:
    if not isinstance(timing, dict):
        raise ValueError("timing must be a dict")
    unknown = sorted(set(timing) - set(TIMING_KEYS))
    missing = sorted(set(TIMING_KEYS) - set(timing))
    if missing:
        raise ValueError(f"timing missing required keys: {missing}")
    if unknown:
        raise ValueError(f"timing carries unknown keys: {unknown}")
    wall_ms = timing["wall_ms"]
    if isinstance(wall_ms, bool) or not isinstance(wall_ms, (int, float)):
        raise ValueError("timing wall_ms must be a number")
    if not math.isfinite(wall_ms) or wall_ms < 0:
        raise ValueError("timing wall_ms must be finite and >= 0")
    return dict(timing)


def _no_duplicate_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate JSON key {key!r} refused")
        seen[key] = value
    return seen


def _no_constants(const):
    raise ValueError(f"non-finite JSON constant {const!r} refused")


def strict_load_receipts(text: str) -> List[Dict[str, Any]]:
    """Parse JSONL receipt records fail-closed: one record per non-empty
    line; duplicate JSON keys and NaN/Infinity constants are refused,
    never silently coerced."""
    if not isinstance(text, str):
        raise ValueError("receipt data must be a string")
    records: List[Dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(
                stripped,
                object_pairs_hook=_no_duplicate_keys,
                parse_constant=_no_constants,
            )
        except ValueError as exc:
            raise ValueError(f"receipt line {line_number} refused: {exc}") from exc
        if not isinstance(record, dict):
            raise ValueError(f"receipt line {line_number} must be a JSON object")
        records.append(record)
    return records


def sign_portability_receipt(
    prev_hash: str,
    measured_at: str,
    candidate_engine: str,
    bundle: dict,
    candidate_trace: dict,
    machine: Optional[dict] = None,
    timing: Optional[dict] = None,
) -> Dict[str, Any]:
    """Sign one portability receipt with an in-package byte-identical replay.

    Fail-closed: the REFERENCE trace is re-computed here via
    ``build_loop_trace`` on the supplied bundle (a tampered or invalid
    bundle is refused by the kernel itself), the candidate trace is
    structurally validated, and the parity verdict is COMPUTED — PASS
    requires exact loop-tax field equality, any mismatch is an honest
    FAIL that is always allowed to be recorded. The receipt chains on
    prev_hash with a canonical-JSON sha256 whole-record hash. Timing, if
    supplied, is REPORTED and structurally unable to influence the verdict.
    """
    _validate_hex64(prev_hash, "prev_hash")
    _validate_measured_at(measured_at)
    _validate_engine_names(REFERENCE_ENGINE, candidate_engine)
    if not isinstance(bundle, dict):
        raise ValueError("bundle must be a dict of attempts + wall_ms")
    allowed_bundle_keys = {"attempts", "wall_ms", "exit", "max_budget"}
    unknown_bundle = sorted(set(bundle) - allowed_bundle_keys)
    if unknown_bundle:
        raise ValueError(f"bundle carries unknown keys: {unknown_bundle}")
    if "attempts" not in bundle:
        raise ValueError("bundle must carry the provider-attempt list under 'attempts'")
    # Byte-identical in-package replay of the reference kernel: any bundle
    # defect raises here, before a receipt can exist.
    result = build_loop_trace(
        bundle.get("attempts"),
        wall_ms=bundle.get("wall_ms"),
        exit=bundle.get("exit"),
        max_budget=bundle.get("max_budget"),
    )
    reference_trace = trace_to_record(result)
    digest = bundle_sha256(bundle)
    candidate_canonical = canonical_trace(candidate_trace, "candidate_trace")
    verdict = "PASS" if reference_trace == candidate_canonical else "FAIL"
    trace_parity = {
        "reference_trace": reference_trace,
        "candidate_trace": candidate_canonical,
        "verdict": verdict,
    }
    clean_parity = _validate_trace_parity(trace_parity)
    engines_profile = probe_engines()
    if not engines_profile["engines"][REFERENCE_ENGINE]["configured"]:
        raise ValueError(
            "the reference engine failed its self-check at signing time; "
            "a receipt never attests a replay by an unavailable engine"
        )
    if machine is None:
        machine = probe_machine()
    _validate_machine(machine)
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "prev_hash": prev_hash,
        "measured_at": measured_at,
        "machine": dict(machine),
        "engines_profile": engines_profile,
        "reference_engine": REFERENCE_ENGINE,
        "candidate_engine": candidate_engine,
        "bundle_sha256": digest,
        "trace_parity": clean_parity,
        "status": clean_parity["verdict"],
    }
    if timing is not None:
        receipt["timing"] = _validate_timing(timing)
        receipt["timing_status"] = TIMING_STATUS
    body = {k: v for k, v in receipt.items() if k != "hash"}
    receipt["hash"] = canonical_sha256(body)
    return receipt


def verify_receipts(receipts: object) -> None:
    """Verify a receipt chain fail-closed (no live probes needed).

    Portability contract: a receipt signed on one host verifies on every
    other host. Whole-record tamper detection via the canonical sha256,
    genesis-anchored prev_hash links, exact key-set schema, and per-field
    validation of measured_at / engines / machine / trace parity / timing,
    with the verdict recomputed from the recorded traces.
    """
    if not isinstance(receipts, list):
        raise ValueError("receipts must be a list")
    expected_prev = GENESIS
    for position, receipt in enumerate(receipts):
        if not isinstance(receipt, dict):
            raise ValueError(f"receipt {position} must be a dict")
        allowed = set(RECEIPT_KEYS)
        if "timing" in receipt or "timing_status" in receipt:
            allowed = allowed | {"timing", "timing_status"}
        unknown = sorted(set(receipt) - allowed)
        if unknown:
            raise ValueError(f"receipt {position} carries unknown keys: {unknown}")
        missing = sorted(set(RECEIPT_KEYS) - set(receipt))
        if missing:
            raise ValueError(f"receipt {position} missing required keys: {missing}")
        if receipt.get("schema") != RECEIPT_SCHEMA:
            raise ValueError(f"receipt {position} schema must be {RECEIPT_SCHEMA!r}")
        if receipt.get("prev_hash") != expected_prev:
            raise ValueError(
                f"receipt {position}: chain link broken (prev_hash mismatch)"
            )
        body = {k: v for k, v in receipt.items() if k != "hash"}
        if canonical_sha256(body) != receipt.get("hash"):
            raise ValueError(f"receipt {position}: hash mismatch (tampered)")
        _validate_measured_at(receipt["measured_at"])
        _validate_engine_names(
            receipt["reference_engine"], receipt["candidate_engine"]
        )
        _validate_hex64(receipt["bundle_sha256"], f"receipt {position} bundle_sha256")
        parity = _validate_trace_parity(receipt["trace_parity"])
        if receipt.get("status") != parity["verdict"]:
            raise ValueError(
                f"receipt {position}: status must mirror trace_parity verdict"
            )
        _validate_machine(receipt["machine"])
        profile = receipt.get("engines_profile")
        if (
            not isinstance(profile, dict)
            or profile.get("status") != PROBE_STATUS
            or profile.get("schema") != PORTABILITY_SCHEMA
            or not isinstance(profile.get("engines"), dict)
        ):
            raise ValueError(
                f"receipt {position}: engines_profile must be a {PROBE_STATUS} probe result"
            )
        for engine, entry in profile["engines"].items():
            if (
                engine not in ENGINES
                or not isinstance(entry, dict)
                or not isinstance(entry.get("configured"), bool)
            ):
                raise ValueError(
                    f"receipt {position}: engines_profile entry {engine!r} "
                    f"is not a valid engine probe"
                )
        if "timing" in receipt or "timing_status" in receipt:
            if not ("timing" in receipt and "timing_status" in receipt):
                raise ValueError(
                    f"receipt {position}: timing and timing_status must appear together"
                )
            if receipt["timing_status"] != TIMING_STATUS:
                raise ValueError(
                    f"receipt {position}: timing_status must be {TIMING_STATUS!r}"
                )
            _validate_timing(receipt["timing"])
        expected_prev = receipt["hash"]
