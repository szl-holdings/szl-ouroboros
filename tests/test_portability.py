# SPDX-License-Identifier: Apache-2.0
# © 2026 SZL Holdings · Stephen P. Lutar · ORCID 0009-0001-0110-4173
"""FA4/TK portability absorb tests — honest and falsifiable."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "torch-ext"))

from szl_ouroboros import build_loop_trace
from szl_ouroboros import portability
from szl_ouroboros.portability import (
    GENESIS,
    RECEIPT_SCHEMA,
    TIMING_STATUS,
    UNAVAILABLE,
    VERDICTS,
    bundle_sha256,
    canonical_sha256,
    canonical_trace,
    probe_engines,
    probe_machine,
    sign_portability_receipt,
    strict_load_receipts,
    trace_to_record,
    verify_receipts,
)


def reference_bundle():
    return {
        "attempts": [
            {"provider": "sovereign", "model": "own-metal", "ok": False, "latency_ms": 220, "node": "tower"},
            {"provider": "sovereign", "model": "own-metal", "ok": True, "latency_ms": 900, "node": "laptop"},
        ],
        "wall_ms": 1300.0,
        "exit": "converged",
        "max_budget": 4,
    }


def reference_trace_for(bundle=None):
    bundle = reference_bundle() if bundle is None else bundle
    return trace_to_record(
        build_loop_trace(
            bundle["attempts"],
            wall_ms=bundle.get("wall_ms"),
            exit=bundle.get("exit"),
            max_budget=bundle.get("max_budget"),
        )
    )


def sign_ok(candidate_trace=None, prev_hash=GENESIS, **kwargs):
    trace = reference_trace_for() if candidate_trace is None else candidate_trace
    return sign_portability_receipt(
        prev_hash=prev_hash,
        measured_at="2026-12-01T07:00:00Z",
        candidate_engine="python-reference",
        bundle=reference_bundle(),
        candidate_trace=trace,
        **kwargs,
    )


class TestProbes:
    def test_python_reference_probed_measured(self):
        profile = probe_engines()
        assert profile["status"] == "MEASURED"
        assert profile["engines"]["python-reference"]["configured"] is True

    def test_typescript_twin_honestly_unmeasurable(self):
        profile = probe_engines()
        assert profile["engines"]["typescript-reference"]["configured"] is False

    def test_machine_reports_measured_or_unavailable(self):
        machine = probe_machine()
        assert set(machine) == {"cpu", "gpu", "ram_gb"}
        assert machine["gpu"] == UNAVAILABLE
        ram = machine["ram_gb"]
        assert ram == UNAVAILABLE or (isinstance(ram, (int, float)) and ram >= 0)
        assert isinstance(machine["cpu"], str) and machine["cpu"]

    def test_bundle_sha_is_measured_from_bytes(self):
        bundle = reference_bundle()
        assert bundle_sha256(bundle) == canonical_sha256(bundle)
        tampered = dict(bundle)
        tampered["wall_ms"] = 1301.0
        assert bundle_sha256(tampered) != bundle_sha256(bundle)


class TestCanonicalTrace:
    def test_roundtrip_from_kernel(self):
        record = reference_trace_for()
        # The known loop-tax arithmetic from the kernel docstring.
        assert record["modelMs"] == 1120.0
        assert record["peakAttemptMs"] == 900.0
        assert record["serializationTaxMs"] == 220.0
        assert record["deadHopMs"] == 220.0
        assert record["overheadMs"] == 180.0
        assert record["exit"] == "converged"
        assert record["withinBudget"] is True

    def test_missing_keys_refused(self):
        record = reference_trace_for()
        del record["modelMs"]
        with pytest.raises(ValueError, match="missing required keys"):
            canonical_trace(record, "candidate_trace")

    def test_unknown_keys_refused(self):
        record = reference_trace_for()
        record["extra"] = 1
        with pytest.raises(ValueError, match="unknown keys"):
            canonical_trace(record, "candidate_trace")

    def test_unknown_exit_refused(self):
        record = reference_trace_for()
        record["exit"] = "vibes"
        with pytest.raises(ValueError, match="exit"):
            canonical_trace(record, "candidate_trace")

    def test_bool_as_number_refused(self):
        record = reference_trace_for()
        record["modelMs"] = True
        with pytest.raises(ValueError, match="modelMs"):
            canonical_trace(record, "candidate_trace")

    def test_within_budget_must_be_real_bool(self):
        record = reference_trace_for()
        record["withinBudget"] = 1
        with pytest.raises(ValueError, match="withinBudget"):
            canonical_trace(record, "candidate_trace")

    def test_negative_and_nonfinite_refused(self):
        record = reference_trace_for()
        record["deadHopMs"] = -0.5
        with pytest.raises(ValueError, match="deadHopMs"):
            canonical_trace(record, "candidate_trace")

    def test_none_wall_permits_none_overhead(self):
        bundle = reference_bundle()
        bundle["wall_ms"] = None
        bundle["exit"] = "converged"
        record = reference_trace_for(bundle)
        assert record["wallMs"] is None
        assert record["overheadMs"] is None

    def test_overhead_without_wall_refused(self):
        record = reference_trace_for()
        record["wallMs"] = None
        with pytest.raises(ValueError, match="contradiction"):
            canonical_trace(record, "candidate_trace")

    def test_steps_must_be_int(self):
        record = reference_trace_for()
        record["steps"] = 2.5
        with pytest.raises(ValueError, match="steps"):
            canonical_trace(record, "candidate_trace")


class TestSigning:
    def test_identical_candidate_signs_pass(self):
        receipt = sign_ok()
        assert receipt["schema"] == RECEIPT_SCHEMA
        assert receipt["status"] == "PASS"
        assert receipt["trace_parity"]["verdict"] == "PASS"
        assert receipt["prev_hash"] == GENESIS
        assert len(receipt["hash"]) == 64

    def test_mismatch_records_honest_fail(self):
        drifted = reference_trace_for()
        drifted["modelMs"] = 1121.0
        receipt = sign_ok(candidate_trace=drifted)
        assert receipt["status"] == "FAIL"
        assert receipt["trace_parity"]["verdict"] == "FAIL"

    def test_no_caller_can_stamp_a_verdict(self):
        drifted = reference_trace_for()
        original = reference_trace_for()
        drifted["peakAttemptMs"] = 901.0
        # A stamped PASS cannot survive: the parity validator recomputes.
        with pytest.raises(ValueError, match="no manufactured green"):
            portability._validate_trace_parity(
                {
                    "reference_trace": drifted,
                    "candidate_trace": original,
                    "verdict": "PASS",
                }
            )

    def test_tampered_bundle_refused_by_kernel(self):
        bundle = reference_bundle()
        bundle["attempts"][0]["latency_ms"] = "fast"
        with pytest.raises(ValueError):
            sign_portability_receipt(
                prev_hash=GENESIS,
                measured_at="2026-12-01T07:00:00Z",
                candidate_engine="python-reference",
                bundle=bundle,
                candidate_trace=reference_trace_for(),
            )

    def test_bad_prev_hash_refused(self):
        with pytest.raises(ValueError, match="prev_hash"):
            sign_ok(prev_hash="0" * 63)

    def test_bad_measured_at_refused(self):
        with pytest.raises(ValueError, match="measured_at"):
            sign_portability_receipt(
                prev_hash=GENESIS,
                measured_at="2026-12-01 07:00:00",
                candidate_engine="python-reference",
                bundle=reference_bundle(),
                candidate_trace=reference_trace_for(),
            )

    def test_unknown_engine_refused(self):
        with pytest.raises(ValueError, match="candidate_engine"):
            sign_portability_receipt(
                prev_hash=GENESIS,
                measured_at="2026-12-01T07:00:00Z",
                candidate_engine="cuda-warp",
                bundle=reference_bundle(),
                candidate_trace=reference_trace_for(),
            )

    def test_unknown_bundle_keys_refused(self):
        bundle = reference_bundle()
        bundle["surprise"] = True
        with pytest.raises(ValueError, match="unknown keys"):
            sign_portability_receipt(
                prev_hash=GENESIS,
                measured_at="2026-12-01T07:00:00Z",
                candidate_engine="python-reference",
                bundle=bundle,
                candidate_trace=reference_trace_for(),
            )

    def test_timing_reported_and_never_gates(self):
        receipt = sign_ok(timing={"wall_ms": 42.0})
        assert receipt["timing_status"] == TIMING_STATUS
        assert receipt["timing"] == {"wall_ms": 42.0}
        # Timing cannot flip a FAIL into a PASS: same drift with timing FAILs.
        drifted = reference_trace_for()
        drifted["modelMs"] = 9999.0
        failing = sign_ok(candidate_trace=drifted, timing={"wall_ms": 0.1})
        assert failing["status"] == "FAIL"

    def test_negative_timing_refused(self):
        with pytest.raises(ValueError, match="wall_ms"):
            sign_ok(timing={"wall_ms": -1.0})


class TestVerification:
    def test_chain_of_three_verifies(self):
        r1 = sign_ok()
        r2 = sign_ok(prev_hash=r1["hash"])
        drifted = reference_trace_for()
        drifted["deadHopMs"] = 0.0
        r3 = sign_ok(candidate_trace=drifted, prev_hash=r2["hash"])
        assert r3["status"] == "FAIL"  # honest FAIL inside a valid chain
        verify_receipts([r1, r2, r3])

    def test_broken_chain_link_refused(self):
        r1 = sign_ok()
        r2 = sign_ok(prev_hash=r1["hash"])
        r2["prev_hash"] = "f" * 64
        with pytest.raises(ValueError, match="chain link broken"):
            verify_receipts([r1, r2])

    def test_tampered_body_refused(self):
        r1 = sign_ok()
        r1["status"] = "FAIL"  # tamper after hashing
        with pytest.raises(ValueError, match="hash mismatch"):
            verify_receipts([r1])

    def test_status_must_mirror_verdict(self):
        r1 = sign_ok()
        r1["status"] = "FAIL"  # status no longer mirrors the recomputed verdict
        body = {k: v for k, v in r1.items() if k != "hash"}
        r1["hash"] = canonical_sha256(body)
        with pytest.raises(ValueError, match="status must mirror"):
            verify_receipts([r1])

    def test_timing_needs_its_status_pair(self):
        r1 = sign_ok(timing={"wall_ms": 5.0})
        del r1["timing_status"]
        body = {k: v for k, v in r1.items() if k != "hash"}
        r1["hash"] = canonical_sha256(body)
        with pytest.raises(ValueError, match="together"):
            verify_receipts([r1])

    def test_genesis_anchor_required(self):
        r1 = sign_ok()
        r1["prev_hash"] = "1" * 64
        body = {k: v for k, v in r1.items() if k != "hash"}
        r1["hash"] = canonical_sha256(body)
        with pytest.raises(ValueError, match="chain link broken"):
            verify_receipts([r1])

    def test_receipt_must_be_list(self):
        with pytest.raises(ValueError, match="list"):
            verify_receipts({"not": "a list"})


class TestStrictLoad:
    def test_jsonl_roundtrip(self):
        r1 = sign_ok()
        r2 = sign_ok(prev_hash=r1["hash"])
        text = "\n".join(json.dumps(r) for r in (r1, r2)) + "\n\n"
        loaded = strict_load_receipts(text)
        assert loaded == [r1, r2]
        verify_receipts(loaded)

    def test_duplicate_keys_refused(self):
        # Hand-written JSON: a Python dict cannot carry duplicate keys, so
        # the raw line must bypass json.dumps.
        line = '{"schema": "a", "schema": "b"}'
        with pytest.raises(ValueError, match="duplicate JSON key"):
            strict_load_receipts(line)

    def test_nan_refused(self):
        line = '{"schema": "x", "wall_ms": NaN}'
        with pytest.raises(ValueError, match="non-finite"):
            strict_load_receipts(line)

    def test_non_string_input_refused(self):
        with pytest.raises(ValueError, match="string"):
            strict_load_receipts(123)

    def test_non_object_line_refused(self):
        with pytest.raises(ValueError, match="JSON object"):
            strict_load_receipts("[1, 2]")


class TestEndToEnd:
    def test_full_lifecycle_pass_fail_pass(self):
        good = sign_ok()
        drifted = reference_trace_for()
        drifted["steps"] = drifted["steps"] + 1
        bad = sign_ok(candidate_trace=drifted, prev_hash=good["hash"])
        bundle = reference_bundle()
        bundle["wall_ms"] = None
        r3 = sign_portability_receipt(
            prev_hash=bad["hash"],
            measured_at="2026-12-01T08:00:00Z",
            candidate_engine="python-reference",
            bundle=bundle,
            candidate_trace=reference_trace_for(bundle),
        )
        chain = [good, bad, r3]
        assert [r["status"] for r in chain] == ["PASS", "FAIL", "PASS"]
        assert r3["trace_parity"]["reference_trace"]["wallMs"] is None
        verify_receipts(chain)
        text = "\n".join(json.dumps(r) for r in chain)
        verify_receipts(strict_load_receipts(text))

    def test_verdicts_constant(self):
        assert VERDICTS == ("PASS", "FAIL")
