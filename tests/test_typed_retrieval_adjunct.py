# SPDX-License-Identifier: Apache-2.0
"""Offline source contract; fixture identities are deliberately synthetic."""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from scripts.bind_typed_retrieval_review import AdjunctError, bind_review_adjunct
from scripts.prepare_codex_frontier_review import (
    EXPECTED_PUBLIC_SOURCES, build_input, canonical_bytes,
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def raw(obj):
    return canonical_bytes(obj)


def packet():
    row = {"schema": "szl.second-brain.frontier-candidate/v1", "id": "frontier:" + "a" * 32,
           "title": "Synthetic fixture", "content": "Fixture only", "content_sha256": sha(b"Fixture only"),
           "source_repository": "szl-holdings/szl-formulas", "source_revision": "1" * 40,
           "source_path": "atlas/formula-atlas.v1.json", "source_kind": "formula-authority",
           "admission": "REFERENCE_AND_CONSTRAINT_INPUT_ONLY",
           "candidate_state": "DISCOVERED_REVIEW_REQUIRED", "content_access": "CONTROLLER_ONLY"}
    candidates = raw(row) + b"\n"
    state = {"schema": "szl.second-brain.frontier-state/v1", "state": "REVIEW_REQUIRED",
             "candidate_count": 1, "candidate_set_sha256": sha(candidates), "source_count": 10,
             "sources": [{"source_id": i, "repository": r, "path": p, "parser": t}
                         for i, (r, p, t) in EXPECTED_PUBLIC_SOURCES.items()],
             "public_content_access": "HANDLES_ONLY", "controller_content_access": "AUTHORIZED_CONTROLLER_ONLY",
             "private_graph_nodes_loaded": 0, "raw_graph_nodes_admitted_to_gradients": 0,
             "training_authority": "NONE", "promotion_authority": "NONE", "execution_authority": "NONE",
             "merge_authority": "NONE", "lambda": "CONJECTURE_1"}
    state["state_sha256"] = sha(raw(state))
    return raw(state), candidates


def fixture():
    # Labels/digests are invented test data, not claims of checker execution.
    source_record = {"id": "leaf", "scope": "fixture", "source": "synthetic-A", "level": 1,
                     "claim": "4", "unit": "cm", "text": "Synthetic observation"}
    leaf = sha(raw(source_record))
    case = {"scope": "fixture", "status": "ABSTAIN_INSUFFICIENT", "answer": None,
            "correct": True, "entropy_bits": 0.0, "gold_evidence": ["leaf"],
            "gold_recall": 1.0, "retrieved": ["leaf"], "source_record_sha256": {"leaf": leaf},
            "evidence": ["leaf"], "independent_sources": 1}
    retrieval = {"schema": "szl.synthetic-typed-retrieval-review/v1", "status": "REVIEW_ONLY",
                 "promotion_authority": "NONE", "receipt_signature": "NOT_EMITTED",
                 "source_sha256": sha(b"synthetic source"),
                 "source_record_files_sha256": {"leaf": leaf}, "source_records": {"leaf": source_record},
                 "source_record_digest_definition": "SHA256 of each independently addressable canonical synthetic record JSON bytes; not external observations",
                 "budget_each": 3,
                 "entropy_definition": "Shannon H in bits over empirical equally-weighted distinct independent-source observations of (value,unit); undefined when empty, not calibrated confidence",
                 "results": {"typed_dag": {"cases": [case], "correct": 1, "total": 1,
                                           "abstained": 1, "mean_gold_recall": 1.0}}}
    outputs = [{"id": "result", "source_labels": ["Synthetic", "Unavailable"], "contains_unavailable": True}]
    out = {"status": "STATIC_CHECKED_UNQUALIFIED", "ir_sha256": sha(b"fixture ir"), "outputs": outputs,
           "reason": None, "line": None, "measurement_verified": False, "proof_verified": False,
           "production_authority": False}
    stdout = raw(out).decode("utf-8")
    mode = {"argv": ["fixture-python", "-B", "fixture-checker.py"],
            "exit_code": 0, "checker_status": out["status"], "ir_sha256": out["ir_sha256"],
            "outputs": outputs, "measurement_verified": False, "proof_verified": False,
            "production_authority": False, "stdout_utf8": stdout,
            "stdout_sha256": sha(stdout.encode())}
    optimized = copy.deepcopy(mode)
    optimized["argv"].insert(1, "-O")
    declaration = "source left is Synthetic\nsource right is Unavailable\njoin result from left and right\nshow result\n"
    record = {"scope": "fixture", "source_receipt_sha256": sha(raw(retrieval)),
              "retrieval_evaluation": {"status": case["status"], "answer": case["answer"],
                  "correct_development_fixture": case["correct"], "entropy_bits": case["entropy_bits"],
                  "gold_evidence": case["gold_evidence"], "gold_recall": case["gold_recall"],
                  "retrieved": case["retrieved"]},
              "static_declaration_ascii": declaration, "static_declaration_sha256": sha(declaration.encode()),
              "source_slots": [{"name": "left", "label": "Synthetic", "record_id": "leaf", "record_sha256": leaf},
                               {"name": "right", "label": "Unavailable", "record_id": None, "record_sha256": None}],
              "willay_static": {"normal": mode, "optimized": optimized}}
    sidecar = {"schema": "szl.synthetic-hirag-willay-review/v1", "status": "REVIEW_ONLY",
               "proof": "NOT_VERIFIED", "signature": "NOT_EMITTED", "training_authority": "NONE",
               "promotion_authority": "NONE", "production_authority": False,
               "retrieval_source_receipt_sha256": sha(raw(retrieval)),
               "retrieval_source_sha256": retrieval["source_sha256"],
               "entropy_definition": retrieval["entropy_definition"], "upstream_pin": "3" * 40,
               "checker_sources_sha256": {x: sha(x.encode()) for x in ("readable_flow.py", "evidence_flow.py", "RECEIPT.json")},
               "source_leaf_count_verified": 1, "checker_invocations": 2, "records": [record]}
    return retrieval, sidecar


def args():
    state, candidates = packet()
    source_revision = "2" * 40
    review, source = build_input(source_revision, state, candidates, required_source_count=10)
    retrieval, sidecar = fixture()
    values = {"input": raw(review), "source_receipt": raw(source),
              "retrieval_receipt": raw(retrieval), "willay_sidecar": raw(sidecar)}
    return {"source_revision": source_revision, "state_raw": state, "candidates_raw": candidates,
            **{k + "_raw": v for k, v in values.items()},
            "expected_file_sha256": {k: sha(v) for k, v in values.items()}}


def rewrite(values, key, fn):
    obj = json.loads(values[key + "_raw"])
    fn(obj)
    values[key + "_raw"] = raw(obj)
    values["expected_file_sha256"][key] = sha(values[key + "_raw"])


def test_binds_exact_review_only_fixture_deterministically():
    values = args()
    original = copy.deepcopy(values)
    out = bind_review_adjunct(**values)
    assert out == bind_review_adjunct(**values)
    assert values == original
    assert out["synthetic_case_count"] == 1
    assert set(out["authority"].values()) == {"NONE"}
    assert out["adjunct_sha256"] == sha(raw({k: v for k, v in out.items() if k != "adjunct_sha256"}))
    assert "Fixture only" not in json.dumps(out)
    assert "candidate" not in out


@pytest.mark.parametrize("key", ["input", "source_receipt", "retrieval_receipt", "willay_sidecar"])
def test_rejects_bytes_even_if_json_equivalent(key):
    values = args()
    values[key + "_raw"] += b" "
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


@pytest.mark.parametrize("key", ["input", "source_receipt", "retrieval_receipt", "willay_sidecar"])
def test_missing_independent_reference(key):
    values = args()
    values["expected_file_sha256"].pop(key)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


def test_rehashed_source_receipt_drift():
    values = args()
    rewrite(values, "source_receipt", lambda r: r.update(candidate_set_sha256="c" * 64))
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


def test_rehashed_input_authority_escalation():
    values = args()
    rewrite(values, "input", lambda r: r["authority"].update(execution="GRANTED"))
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


@pytest.mark.parametrize("field,value", [("production_authority", True), ("execution_authority", "GRANTED"), ("training_authority", "GRANTED"),
                                         ("promotion_authority", "GRANTED"), ("proof", "VERIFIED"),
                                         ("signature", "SIGNED"), ("retrieval_source_receipt_sha256", "d" * 64)])
def test_rehashed_sidecar_authority_or_source_drift(field, value):
    values = args()
    rewrite(values, "willay_sidecar", lambda s: s.update({field: value}))
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


@pytest.mark.parametrize("mutation", [
    lambda s: s["records"][0]["retrieval_evaluation"].update(answer="invented"),
    lambda s: s["records"][0]["source_slots"][1].update(label="Synthetic"),
    lambda s: s["records"][0]["willay_static"]["normal"].update(proof_verified=True),
    lambda s: s["records"][0]["willay_static"]["normal"].update(stdout_utf8="{}"),
    lambda s: s.update(records=[]),
])
def test_rehashed_case_binding_rejected(mutation):
    values = args()
    rewrite(values, "willay_sidecar", mutation)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


def test_missing_source_state():
    values = args()
    values["state_raw"] = b""
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


def test_state_rehashed_but_wrong_source_count():
    values = args()
    state = json.loads(values["state_raw"])
    state.pop("state_sha256")
    state["source_count"] = 1
    state["state_sha256"] = sha(raw(state))
    values["state_raw"] = raw(state)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


@pytest.mark.parametrize("suffix", [b',"status":"REVIEW_ONLY"}', b',"unknown":NaN}', b',"unknown":1e400}'])
def test_ambiguous_or_nonfinite_json_rejected(suffix):
    values = args()
    changed = values["willay_sidecar_raw"][:-1] + suffix
    values["willay_sidecar_raw"] = changed
    values["expected_file_sha256"]["willay_sidecar"] = sha(changed)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)

@pytest.mark.parametrize("key", ["source_receipt", "input", "retrieval_receipt", "willay_sidecar"])
def test_missing_raw_file(key):
    values = args()
    values[key + "_raw"] = b""
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


def test_retrieval_authority_escalation_even_with_new_sidecar_reference():
    values = args()
    rewrite(values, "retrieval_receipt", lambda r: r.update(training_authority="GRANTED"))
    digest = values["expected_file_sha256"]["retrieval_receipt"]
    def rebind(sidecar):
        sidecar["retrieval_source_receipt_sha256"] = digest
        sidecar["records"][0]["source_receipt_sha256"] = digest
    rewrite(values, "willay_sidecar", rebind)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)

def omit_slot_names(sidecar):
    for slot in sidecar["records"][0]["source_slots"]:
        slot.pop("name")


def rehash_declaration(sidecar, declaration):
    record = sidecar["records"][0]
    record["static_declaration_ascii"] = declaration
    record["static_declaration_sha256"] = sha(declaration.encode("ascii"))


def rehash_outputs(sidecar, outputs):
    for mode in sidecar["records"][0]["willay_static"].values():
        mode["outputs"] = outputs
        stdout = json.loads(mode["stdout_utf8"])
        stdout["outputs"] = outputs
        mode["stdout_utf8"] = raw(stdout).decode("utf-8")
        mode["stdout_sha256"] = sha(mode["stdout_utf8"].encode())


@pytest.mark.parametrize("mutation", [
    omit_slot_names,
    lambda s: s["records"][0].update(production_authority=True),
    lambda s: rehash_declaration(s, ""),
    lambda s: rehash_declaration(s, "source left is Unavailable\nsource right is Synthetic\njoin result from left and right\nshow result\n"),
    lambda s: s["records"][0]["source_slots"].reverse(),
    lambda s: s["records"][0]["source_slots"][0].update(name="right"),
    lambda s: s["records"][0]["source_slots"][0].update(execution_authority="GRANTED"),
    lambda s: rehash_outputs(s, [{"id": "result", "source_labels": ["Synthetic"], "contains_unavailable": False}]),
    lambda s: s["records"][0]["willay_static"]["normal"].update(extra="not allowed"),
    lambda s: s["records"][0]["willay_static"]["optimized"].update(argv=["fixture-python", "-B", "fixture-checker.py"]),
])
def test_digest_consistent_malformed_nested_fixture_rejected(mutation):
    values = args()
    rewrite(values, "willay_sidecar", mutation)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


@pytest.mark.parametrize("missing", [True, False])
def test_both_entropy_definitions_absent_or_empty_even_after_rebinding(missing):
    values = args()
    def strip_entropy(receipt):
        if missing:
            receipt.pop("entropy_definition")
        else:
            receipt["entropy_definition"] = " "
    rewrite(values, "retrieval_receipt", strip_entropy)
    digest = values["expected_file_sha256"]["retrieval_receipt"]
    def sidecar_mutation(sidecar):
        strip_entropy(sidecar)
        sidecar["retrieval_source_receipt_sha256"] = digest
        sidecar["records"][0]["source_receipt_sha256"] = digest
    rewrite(values, "willay_sidecar", sidecar_mutation)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)

def rebind_retrieval_case(values, mutation):
    def change(receipt):
        mutation(receipt["results"]["typed_dag"]["cases"][0])
    rewrite(values, "retrieval_receipt", change)
    receipt = json.loads(values["retrieval_receipt_raw"])
    case = receipt["results"]["typed_dag"]["cases"][0]
    digest = values["expected_file_sha256"]["retrieval_receipt"]
    def sidecar_change(sidecar):
        sidecar["retrieval_source_receipt_sha256"] = digest
        record = sidecar["records"][0]
        record["source_receipt_sha256"] = digest
        evaluation = record["retrieval_evaluation"]
        for k in ("status", "answer", "entropy_bits", "gold_evidence", "gold_recall", "retrieved"):
            evaluation[k] = case[k]
        evaluation["correct_development_fixture"] = case["correct"]
    rewrite(values, "willay_sidecar", sidecar_change)


@pytest.mark.parametrize("mutation", [
    lambda c: c.update(retrieved=[]),
    lambda c: c.update(independent_sources=99),
    lambda c: c.update(gold_recall=2.0),
    lambda c: c.update(status="UNKNOWN_FIELD"),
    lambda c: c.update(retrieved=["leaf", "leaf"]),
    lambda c: c.update(evidence=["leaf", "leaf"]),
    lambda c: c.update(gold_evidence=["leaf", "leaf"]),
    lambda c: c.update(independent_sources=True),
    lambda c: c.update(gold_recall=True),
    lambda c: c.update(gold_recall=0.0),
    lambda c: c.update(gold_evidence=[], gold_recall=1.0),
    lambda c: c.update(entropy_bits=None),
    lambda c: c.update(entropy_bits=True),
    lambda c: c.update(entropy_bits=1.0),
    lambda c: c.update(entropy_bits=-1.0),
    lambda c: c.update(answer="4"),
    lambda c: c.update(status="ANSWER_SYNTHETIC", answer="4"),
    lambda c: c.update(correct=1),
    lambda c: c.update(gold_evidence=["not-a-source"]),
    lambda c: c.update(retrieved=["leaf", "a", "b", "c"]),
    lambda c: c.update(retrieved=["leaf", 123]),
    lambda c: c.update(source_record_sha256={"leaf": "f" * 64}),
])
def test_digest_consistent_malformed_retrieval_case_rejected(mutation):
    values = args()
    rebind_retrieval_case(values, mutation)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


@pytest.mark.parametrize("field,value", [("scope", "other"), ("source", "changed"),
                                         ("claim", "9"), ("level", True)])
def test_source_record_bytes_and_scope_are_required(field, value):
    values = args()
    rewrite(values, "retrieval_receipt", lambda r: r["source_records"]["leaf"].update({field: value}))
    digest = values["expected_file_sha256"]["retrieval_receipt"]
    def sidecar_change(sidecar):
        sidecar["retrieval_source_receipt_sha256"] = digest
        sidecar["records"][0]["source_receipt_sha256"] = digest
    rewrite(values, "willay_sidecar", sidecar_change)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


def test_rehashed_source_record_scope_still_rejected():
    values = args()
    def mutate(retrieval):
        record = retrieval["source_records"]["leaf"]
        record["scope"] = "other"
        leaf_hash = sha(raw(record))
        retrieval["source_record_files_sha256"]["leaf"] = leaf_hash
        retrieval["results"]["typed_dag"]["cases"][0]["source_record_sha256"]["leaf"] = leaf_hash
    rewrite(values, "retrieval_receipt", mutate)
    digest = values["expected_file_sha256"]["retrieval_receipt"]
    record_hash = json.loads(values["retrieval_receipt_raw"])["source_record_files_sha256"]["leaf"]
    def sidecar_change(sidecar):
        sidecar["retrieval_source_receipt_sha256"] = digest
        record = sidecar["records"][0]
        record["source_receipt_sha256"] = digest
        record["source_slots"][0]["record_sha256"] = record_hash
    rewrite(values, "willay_sidecar", sidecar_change)
    with pytest.raises(AdjunctError):
        bind_review_adjunct(**values)


def test_reported_correctness_is_not_elevated_to_oracle_truth():
    values = args()
    rebind_retrieval_case(values, lambda c: c.update(correct=False))
    # Correctness is a declared test label; recompute only aggregate consistency.
    rewrite(values, "retrieval_receipt", lambda r: r["results"]["typed_dag"].update(correct=0))
    digest = values["expected_file_sha256"]["retrieval_receipt"]
    def sidecar_change(sidecar):
        sidecar["retrieval_source_receipt_sha256"] = digest
        sidecar["records"][0]["source_receipt_sha256"] = digest
    rewrite(values, "willay_sidecar", sidecar_change)
    out = bind_review_adjunct(**values)
    assert out["proof"] == "NOT_VERIFIED"
    assert set(out["authority"].values()) == {"NONE"}
