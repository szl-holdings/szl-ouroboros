# SPDX-License-Identifier: Apache-2.0
"""Opt-in offline binder for synthetic typed-retrieval review evidence.

This is not a reviewer, receipt signer, provenance oracle or production workflow.
It emits a separate owner-review adjunct, never modifies an existing packet and
never treats a synthetic fixture as evidence for a candidate recommendation.
Expected digests must be supplied from independently retained references;
matching bytes alone does not establish authorization or provenance.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from typing import Any

from scripts.prepare_codex_frontier_review import (
    EXPECTED_PUBLIC_SOURCE_COUNT,
    MAX_CANDIDATE_BYTES,
    MAX_STATE_BYTES,
    PacketError,
    SnapshotError,
    build_input,
    canonical_bytes,
)

_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_MAX_REVIEW_BYTES = 1024 * 1024
_MAX_CASES = 64
_MAX_RETRIEVAL_BUDGET = 32
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_ENTROPY_DEFINITION = (
    "Shannon H in bits over empirical equally-weighted distinct independent-source "
    "observations of (value,unit); undefined when empty, not calibrated confidence"
)
_RECORD_DIGEST_DEFINITION = (
    "SHA256 of each independently addressable canonical synthetic record JSON bytes; "
    "not external observations"
)
_FILE_KEYS = {"input", "source_receipt", "retrieval_receipt", "willay_sidecar"}


class AdjunctError(ValueError):
    """An offline adjunct crossed its byte, identity or authority boundary."""


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise AdjunctError(reason)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _digest(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value)) and value != "0" * 64


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        _require(key not in result, "duplicate JSON member")
        result[key] = value
    return result


def _nonfinite(_: str) -> float:
    raise AdjunctError("nonfinite JSON number")


def _finite(value: str) -> float:
    result = float(value)
    _require(math.isfinite(result), "nonfinite JSON number")
    return result


def _integer(value: str) -> int:
    _require(len(value) <= 128, "oversized JSON integer")
    return int(value)


def _object(raw: bytes, *, limit: int = _MAX_REVIEW_BYTES) -> dict[str, Any]:
    _require(type(raw) is bytes and 0 < len(raw) <= limit, "missing or oversized JSON object")
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique, parse_float=_finite,
            parse_constant=_nonfinite, parse_int=_integer,
        )
        _require(isinstance(value, dict), "expected JSON object")
        canonical_bytes(value)  # reject unpaired surrogates before binding
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise AdjunctError("invalid JSON object") from error
    return value


def _same(left: Any, right: Any) -> bool:
    return canonical_bytes(left) == canonical_bytes(right)


def _exact_fields(value: Any, fields: set[str], reason: str) -> None:
    _require(isinstance(value, dict) and set(value) == fields, reason)


def _case_map(rows: Any) -> dict[str, dict[str, Any]]:
    _require(isinstance(rows, list) and 0 < len(rows) <= _MAX_CASES, "invalid fixture case count")
    result = {}
    for row in rows:
        _require(isinstance(row, dict), "invalid fixture case")
        scope = row.get("scope")
        _require(isinstance(scope, str) and 0 < len(scope) <= 128 and scope not in result,
                 "invalid or duplicate fixture scope")
        result[scope] = row
    return result


def _id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _ids(value: Any, maximum: int, reason: str) -> list[str]:
    _require(isinstance(value, list) and len(value) <= maximum
             and all(_id(key) for key in value) and len(set(value)) == len(value), reason)
    return value


def _number(value: Any, minimum: float, maximum: float | None = None) -> bool:
    return (type(value) in (int, float) and math.isfinite(value) and value >= minimum
            and (maximum is None or value <= maximum))


def _record_catalog(retrieval: dict[str, Any], hashes: dict[str, str]) -> dict[str, dict[str, Any]]:
    # This checks original retained synthetic source-record bytes only. Source
    # labels and gold IDs are fixture declarations, not real-world independence,
    # measurements, external provenance, or independently adjudicated gold truth.
    _require(retrieval.get("source_record_digest_definition") == _RECORD_DIGEST_DEFINITION,
             "source record digest definition")
    records = retrieval.get("source_records")
    _require(isinstance(records, dict) and set(records) == set(hashes),
             "source record inventory mismatch")
    for key, record in records.items():
        _exact_fields(record, {"id", "level", "text", "scope", "claim", "unit", "source"},
                      "synthetic source record fields")
        _require(_id(key) and record["id"] == key and _id(record["scope"])
                 and _id(record["source"]) and type(record["level"]) is int
                 and record["level"] in (1, 2), "synthetic source identity mismatch")
        _require(all(isinstance(record[k], str) and record[k].isascii()
                     and bool(record[k].strip()) and len(record[k]) <= 8192
                     for k in ("claim", "unit", "text")), "synthetic source record values")
        # Source fixture canonical encoding is ASCII; verified above, so the
        # existing canonical_bytes function produces the same exact record bytes.
        _require(_sha(canonical_bytes(record)) == hashes[key], "synthetic source record byte mismatch")
    return records


def _validate_retrieval_case(row: dict[str, Any], records: dict[str, dict[str, Any]],
                             hashes: dict[str, str], budget: int) -> None:
    _exact_fields(row, {"scope", "status", "answer", "correct", "entropy_bits",
                        "gold_evidence", "gold_recall", "retrieved", "source_record_sha256",
                        "evidence", "independent_sources"}, "retrieval fixture case fields")
    scope = row["scope"]
    _require(_id(scope) and type(row["correct"]) is bool, "fixture scope or reported correctness type")
    retrieved = _ids(row["retrieved"], budget, "retrieved ID budget or uniqueness")
    evidence = _ids(row["evidence"], 2, "evidence ID budget or uniqueness")
    gold = _ids(row["gold_evidence"], 2, "gold ID budget or uniqueness")
    _require(set(evidence) <= set(retrieved), "evidence is not a subset of retrieved IDs")
    _require(all(key in records and records[key]["scope"] == scope for key in gold),
             "gold scope or source record mismatch")
    # Navigation IDs are opaque: this receipt has record bytes only for claim
    # leaves, not the complete graph. Such IDs never count as evidence.
    representatives = {}
    for key in retrieved:
        if key not in records:
            continue
        record = records[key]
        _require(record["scope"] == scope, "retrieved source scope mismatch")
        source = record["source"]
        signature = (record["claim"], record["unit"])
        if source in representatives:
            _require(representatives[source][1] == signature, "contradictory repeated source label")
        else:
            representatives[source] = (key, signature)
    expected_evidence = sorted(key for key, _ in representatives.values())
    _require(evidence == expected_evidence and type(row["independent_sources"]) is int
             and row["independent_sources"] == len(representatives),
             "source label representatives or count mismatch")
    _require(_same(row["source_record_sha256"], {key: hashes[key] for key in evidence}),
             "source evidence digest set mismatch")
    expected_recall = len(set(gold) & set(retrieved)) / len(gold) if gold else None
    recall = row["gold_recall"]
    _require((expected_recall is None and recall is None)
             or (expected_recall is not None and _number(recall, 0.0, 1.0)
                 and recall == expected_recall), "gold recall mismatch")
    counts = Counter(signature for _, signature in representatives.values())
    total = len(representatives)
    entropy = -sum((n / total) * math.log2(n / total) for n in counts.values()) if total else None
    observed_entropy = row["entropy_bits"]
    _require((entropy is None and observed_entropy is None)
             or (entropy is not None and _number(observed_entropy, 0.0)
                 and observed_entropy == entropy), "descriptive source entropy mismatch")
    # Exactly the four states emitted by the retained fixture's complete-case
    # evaluator. This is internal synthetic consistency, not model correctness.
    if any(unit != "cm" for _, unit in counts):
        status, answer = "ABSTAIN_UNIT", None
    elif len(counts) > 1:
        status, answer = "ABSTAIN_CONTRADICTION", None
    elif total < 2:
        status, answer = "ABSTAIN_INSUFFICIENT", None
    else:
        status, answer = "ANSWER_SYNTHETIC", next(iter(counts))[0]
    _require(row["status"] == status and _same(row["answer"], answer),
             "synthetic verdict or answer mismatch")


def _validate_typed_result(result: dict[str, Any], rows: dict[str, dict[str, Any]]) -> None:
    _exact_fields(result, {"correct", "total", "abstained", "mean_gold_recall", "cases"},
                  "typed retrieval summary fields")
    vals = list(rows.values())
    recalls = [row["gold_recall"] for row in vals if row["gold_recall"] is not None]
    mean = sum(recalls) / len(recalls) if recalls else None
    _require(all(type(result[k]) is int for k in ("correct", "total", "abstained"))
             and result["correct"] == sum(row["correct"] for row in vals)
             and result["total"] == len(vals)
             and result["abstained"] == sum(row["answer"] is None for row in vals),
             "typed retrieval summary count mismatch")
    observed = result["mean_gold_recall"]
    _require((mean is None and observed is None)
             or (mean is not None and _number(observed, 0.0, 1.0) and observed == mean),
             "typed retrieval mean recall mismatch")


def _no_extra_authority(value: dict[str, Any]) -> bool:
    return all(k not in value or value[k] == "NONE" for k in (
        "training_authority", "promotion_authority", "execution_authority",
        "merge_authority", "provider_mutation",
    )) and ("production_authority" not in value or value["production_authority"] is False)


def _check_sidecar(sidecar: dict[str, Any], retrieval: dict[str, Any], retrieval_sha: str) -> int:
    _require(_no_extra_authority(retrieval) and _no_extra_authority(sidecar), "fixture authority drift")
    _require(retrieval.get("schema") == "szl.synthetic-typed-retrieval-review/v1"
             and retrieval.get("status") == "REVIEW_ONLY"
             and retrieval.get("promotion_authority") == "NONE"
             and retrieval.get("receipt_signature") == "NOT_EMITTED", "retrieval fixture authority drift")
    _require(sidecar.get("schema") == "szl.synthetic-hirag-willay-review/v1"
             and sidecar.get("status") == "REVIEW_ONLY"
             and sidecar.get("proof") == "NOT_VERIFIED"
             and sidecar.get("signature") == "NOT_EMITTED"
             and sidecar.get("training_authority") == "NONE"
             and sidecar.get("promotion_authority") == "NONE"
             and sidecar.get("production_authority") is False, "Willay fixture authority drift")
    _require(sidecar.get("retrieval_source_receipt_sha256") == retrieval_sha
             and _digest(retrieval.get("source_sha256"))
             and sidecar.get("retrieval_source_sha256") == retrieval["source_sha256"],
             "retrieval receipt identity mismatch")
    entropy = retrieval.get("entropy_definition")
    _require(entropy == _ENTROPY_DEFINITION
             and _same(sidecar.get("entropy_definition"), entropy), "entropy definition missing or mismatch")
    pin = sidecar.get("upstream_pin")
    _require(isinstance(pin, str) and bool(_HEX40.fullmatch(pin)) and pin != "0" * 40,
             "missing Willay source revision")
    sources = sidecar.get("checker_sources_sha256")
    _require(isinstance(sources, dict) and set(sources) == {
        "readable_flow.py", "evidence_flow.py", "RECEIPT.json"
    } and all(_digest(x) for x in sources.values()), "missing checker source binding")
    leaf_hashes = retrieval.get("source_record_files_sha256")
    _require(isinstance(leaf_hashes, dict) and len(leaf_hashes) <= 2 * _MAX_CASES
             and all(_digest(d) for d in leaf_hashes.values())
             and type(sidecar.get("source_leaf_count_verified")) is int
             and sidecar["source_leaf_count_verified"] == len(leaf_hashes), "leaf digest binding mismatch")
    budget = retrieval.get("budget_each")
    _require(type(budget) is int and 1 <= budget <= _MAX_RETRIEVAL_BUDGET, "retrieval budget mismatch")
    records = _record_catalog(retrieval, leaf_hashes)
    typed = retrieval["results"]["typed_dag"]
    expected = _case_map(typed["cases"])
    for row in expected.values():
        _validate_retrieval_case(row, records, leaf_hashes, budget)
    _validate_typed_result(typed, expected)
    actual = _case_map(sidecar.get("records"))
    _require(actual.keys() == expected.keys(), "fixture case set mismatch")
    _require(type(sidecar.get("checker_invocations")) is int
             and sidecar["checker_invocations"] == 2 * len(actual), "checker coverage mismatch")
    for scope, record in actual.items():
        row = expected[scope]
        _exact_fields(record, {"scope", "source_receipt_sha256", "retrieval_evaluation",
                              "static_declaration_ascii", "static_declaration_sha256",
                              "source_slots", "willay_static"}, "fixture sidecar case fields")
        evaluation = {
            "status": row["status"], "answer": row["answer"],
            "correct_development_fixture": row["correct"], "entropy_bits": row["entropy_bits"],
            "gold_evidence": row["gold_evidence"], "gold_recall": row["gold_recall"],
            "retrieved": row["retrieved"],
        }
        _require(record.get("source_receipt_sha256") == retrieval_sha
                 and _same(record.get("retrieval_evaluation"), evaluation),
                 "retrieval evaluation binding mismatch")
        declarations = record.get("static_declaration_ascii")
        _require(isinstance(declarations, str) and bool(declarations) and declarations.isascii()
                 and _sha(declarations.encode("ascii")) == record.get("static_declaration_sha256"),
                 "declaration byte binding mismatch")
        slots = record.get("source_slots")
        _require(isinstance(slots, list) and len(slots) == 2, "source slot shape mismatch")
        claims = {}
        evidence = row.get("evidence")
        _require(isinstance(evidence, list) and len(evidence) <= 2
                 and all(isinstance(key, str) and bool(key) for key in evidence)
                 and len(set(evidence)) == len(evidence), "retrieved evidence identity shape")
        labels = []
        for i, (slot, name) in enumerate(zip(slots, ("left", "right"))):
            _exact_fields(slot, {"name", "label", "record_id", "record_sha256"},
                          "source slot shape mismatch")
            _require(slot["name"] == name
                     and slot["record_id"] == (evidence[i] if i < len(evidence) else None),
                     "source slot order or identity mismatch")
            key = slot["record_id"]
            digest = slot["record_sha256"]
            if key is None:
                _require(digest is None and slot.get("label") == "Unavailable", "missing source label drift")
            else:
                _require(isinstance(key, str) and key not in claims and _digest(digest)
                         and leaf_hashes.get(key) == digest and slot.get("label") == "Synthetic",
                         "synthetic source label or digest drift")
                claims[key] = digest
            labels.append(slot["label"])
        _require(_same(claims, row.get("source_record_sha256")), "retrieved leaf set mismatch")
        # This fixture uses the pinned readable-flow declaration grammar, not arbitrary
        # Willay programs. The two source labels must match the exact joined declaration.
        expected_declaration = (
            f"source left is {labels[0]}\nsource right is {labels[1]}\n"
            "join result from left and right\nshow result\n"
        )
        _require(declarations == expected_declaration, "declaration labels or grammar mismatch")
        expected_outputs = [{"id": "result", "source_labels": sorted(set(labels)),
                             "contains_unavailable": "Unavailable" in labels}]
        modes = record.get("willay_static")
        _require(isinstance(modes, dict) and set(modes) == {"normal", "optimized"}, "checker mode coverage")
        for mode, result in modes.items():
            _exact_fields(result, {"argv", "exit_code", "checker_status", "stdout_sha256",
                                   "stdout_utf8", "ir_sha256", "outputs", "measurement_verified",
                                   "proof_verified", "production_authority"}, "checker result fields")
            argv = result["argv"]
            flags = ["-O", "-B"] if mode == "optimized" else ["-B"]
            _require(isinstance(argv, list) and len(argv) == len(flags) + 2
                     and all(isinstance(x, str) and bool(x) for x in argv)
                     and argv[1:-1] == flags, "checker invocation mode mismatch")
            _require(type(result.get("exit_code")) is int
                     and result["exit_code"] == 0 and result.get("checker_status") == "STATIC_CHECKED_UNQUALIFIED"
                     and all(result.get(k) is False for k in ("measurement_verified", "proof_verified", "production_authority"))
                     and _digest(result.get("ir_sha256")), "checker authority or output drift")
            stdout = result.get("stdout_utf8")
            _require(isinstance(stdout, str) and _sha(stdout.encode("utf-8")) == result.get("stdout_sha256"),
                     "checker output byte digest mismatch")
            parsed = _object(stdout.encode("utf-8"))
            _exact_fields(parsed, {"status", "reason", "line", "ir_sha256", "outputs",
                                   "measurement_verified", "proof_verified", "production_authority"},
                          "checker stdout fields")
            _require(parsed.get("status") == result["checker_status"]
                     and parsed.get("reason") is None and parsed.get("line") is None
                     and parsed.get("ir_sha256") == result["ir_sha256"]
                     and _same(parsed.get("outputs"), result.get("outputs"))
                     and _same(parsed.get("outputs"), expected_outputs)
                     and all(parsed.get(k) is False for k in ("measurement_verified", "proof_verified", "production_authority")),
                     "checker output binding mismatch")
        _require(modes["normal"]["stdout_sha256"] == modes["optimized"]["stdout_sha256"],
                 "checker mode drift")
    return len(actual)


def bind_review_adjunct(
    *, source_revision: str, state_raw: bytes, candidates_raw: bytes,
    input_raw: bytes, source_receipt_raw: bytes, retrieval_receipt_raw: bytes,
    willay_sidecar_raw: bytes, expected_file_sha256: dict[str, str],
) -> dict[str, Any]:
    """Bind exact public-review input and independent synthetic fixture receipts.

    Opt-in pure function; caller owns reference authenticity. The returned
    adjunct contains no candidate content, raw evidence or executable actions.
    Internal source-label counts, verdict and recall are recomputed over synthetic
    records; declared gold relevance, reported correctness and true source
    independence are not independently proven. Unmapped navigation IDs are
    opaque. No current workflow calls this adapter.
    """
    _require(isinstance(source_revision, str) and bool(_HEX40.fullmatch(source_revision))
             and source_revision != "0" * 40, "missing exact source revision")
    _require(isinstance(expected_file_sha256, dict) and set(expected_file_sha256) == _FILE_KEYS
             and all(_digest(v) for v in expected_file_sha256.values()), "missing independent file references")
    inputs = {"input": input_raw, "source_receipt": source_receipt_raw,
              "retrieval_receipt": retrieval_receipt_raw, "willay_sidecar": willay_sidecar_raw}
    parsed = {}
    for key, raw in inputs.items():
        parsed[key] = _object(raw)
        _require(_sha(raw) == expected_file_sha256[key], "expected file digest mismatch")
    state = _object(state_raw, limit=MAX_STATE_BYTES)
    _require(type(candidates_raw) is bytes and 0 < len(candidates_raw) <= MAX_CANDIDATE_BYTES,
             "missing or oversized candidate set")
    for line in candidates_raw.splitlines():
        if line.strip():
            _object(line)
    _require(all(type(state.get(k)) is int and state[k] == 0 for k in (
        "private_graph_nodes_loaded", "raw_graph_nodes_admitted_to_gradients")), "private graph boundary drift")
    _require(state.get("state_sha256") == _sha(canonical_bytes({
        k: v for k, v in state.items() if k != "state_sha256"
    })), "state canonical digest mismatch")
    try:
        rebuilt, source = build_input(source_revision, state_raw, candidates_raw,
                                      required_source_count=EXPECTED_PUBLIC_SOURCE_COUNT)
        _require(_same(rebuilt, parsed["input"]) and _same(source, parsed["source_receipt"]),
                 "review input or source receipt differs from exact rebuild")
        count = _check_sidecar(parsed["willay_sidecar"], parsed["retrieval_receipt"],
                               expected_file_sha256["retrieval_receipt"])
    except AdjunctError:
        raise
    except (PacketError, SnapshotError, KeyError, TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise AdjunctError("review or synthetic fixture binding rejected") from error
    result = {
        "schema": "szl.ouroboros.typed-retrieval-adjunct-review/v1",
        "status": "REVIEW_ONLY", "relation": "INDEPENDENT_SYNTHETIC_CONTRACT_TEST_NOT_CANDIDATE_EVIDENCE",
        "source_revision": source_revision, "candidate_set_sha256": source["candidate_set_sha256"],
        "input_sha256": rebuilt["input_sha256"], "source_receipt_sha256": source["receipt_sha256"],
        "file_sha256": dict(sorted(expected_file_sha256.items())), "synthetic_case_count": count,
        "proof": "NOT_VERIFIED", "signature": "NOT_EMITTED",
        "authority": {"training": "NONE", "promotion": "NONE", "execution": "NONE",
                      "merge": "NONE", "provider_mutation": "NONE"},
    }
    result["adjunct_sha256"] = _sha(canonical_bytes(result))
    return result
