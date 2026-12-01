# SPDX-License-Identifier: Apache-2.0
# © 2026 SZL Holdings · honest tests — falsifiable Ayllu Ñawpa Yachay checks.
"""Tests for szl_ouroboros.ayllu — the append-only capability DAG.

Honest: every revocation cascade here is FALSIFIABLE — a wrong traversal
would flip these asserts. Nothing is fabricated: unmatched retrieval returns
[] and an unmeasured wall yields None (UNAVAILABLE).
"""
import json
import os
import sys

sys.path.insert(
    0,
    os.path.join(os.path.dirname(__file__), "..", "torch-ext"),
)

import pytest

from szl_ouroboros import ayllu  # noqa: E402


def node(node_id: str, text: str = "", kind: str = "receipt") -> dict:
    return {
        "id": node_id,
        "kind": kind,
        "digest": "ab" * 32,
        "text": text,
    }


def chain(graph, *ids: str, text: str = "") -> None:
    """Add ids in order and derive each from the previous one."""
    for node_id in ids:
        graph.add_node(node(node_id, text=text))
    for parent, child in zip(ids, ids[1:]):
        graph.add_edge(parent, child)


class TestConstruction:
    def test_add_node_and_edge(self):
        g = ayllu.AylluGraph()
        g.add_node(node("a", text="alpha"))
        g.add_node(node("b", text="beta"))
        g.add_edge("a", "b")
        report = g.invariants()
        assert report["acyclic"] is True
        assert report["nodes"] == 2
        assert report["edges"] == 1
        assert report["appendOnly"] is True

    def test_duplicate_id_refused(self):
        g = ayllu.AylluGraph()
        g.add_node(node("a"))
        with pytest.raises(ValueError, match="append-only"):
            g.add_node(node("a"))

    def test_unknown_node_keys_refused(self):
        bad = node("a")
        bad["surprise"] = 1
        with pytest.raises(ValueError, match="unknown keys"):
            g = ayllu.AylluGraph()
            g.add_node(bad)

    def test_missing_node_keys_refused(self):
        bad = node("a")
        del bad["digest"]
        with pytest.raises(ValueError, match="missing required keys"):
            ayllu.AylluGraph().add_node(bad)

    def test_bad_digest_refused(self):
        for digest in ("", "xyz", "a" * 63, "A" * 64, 64):
            bad = node("a")
            bad["digest"] = digest
            with pytest.raises(ValueError, match="digest"):
                ayllu.AylluGraph().add_node(bad)

    def test_empty_id_or_kind_refused(self):
        for key in ("id", "kind"):
            bad = node("a")
            bad[key] = "  "
            with pytest.raises(ValueError):
                ayllu.AylluGraph().add_node(bad)

    def test_edge_to_missing_node_refused(self):
        g = ayllu.AylluGraph()
        g.add_node(node("a"))
        with pytest.raises(ValueError, match="existing"):
            g.add_edge("a", "missing")
        with pytest.raises(ValueError, match="existing"):
            g.add_edge("missing", "a")

    def test_self_edge_refused(self):
        g = ayllu.AylluGraph()
        g.add_node(node("a"))
        with pytest.raises(ValueError, match="self-edges"):
            g.add_edge("a", "a")

    def test_cycle_refused_at_mutation(self):
        g = ayllu.AylluGraph()
        chain(g, "a", "b", "c")
        with pytest.raises(ValueError, match="cycle"):
            g.add_edge("c", "a")

    def test_duplicate_edge_refused(self):
        g = ayllu.AylluGraph()
        chain(g, "a", "b")
        with pytest.raises(ValueError, match="already exists"):
            g.add_edge("a", "b")

    def test_diamond_is_allowed(self):
        g = ayllu.AylluGraph()
        for node_id in ("root", "left", "right"):
            g.add_node(node(node_id))
        g.add_node(node("sink"))
        g.add_edge("root", "left")
        g.add_edge("root", "right")
        g.add_edge("left", "sink")
        g.add_edge("right", "sink")
        assert g.invariants()["acyclic"] is True


class TestRevocation:
    def test_revoke_cascades_to_all_descendants(self):
        g = ayllu.AylluGraph()
        chain(g, "root", "mid", "leaf")
        g.add_node(node("outsider"))
        receipt = g.revoke("root", reason="upstream invalidated")
        assert receipt["revoked"] == ["leaf", "mid", "root"]
        assert g.is_revoked("leaf") is True
        assert g.is_revoked("outsider") is False

    def test_revoked_capability_never_satisfies(self):
        g = ayllu.AylluGraph()
        chain(g, "root", "child")
        assert g.assert_capability("child") == "child"
        g.revoke("root", reason="upstream invalidated")
        with pytest.raises(ValueError, match="revoked"):
            g.assert_capability("child")
        with pytest.raises(ValueError, match="revoked"):
            g.assert_capability("root")

    def test_missing_capability_fails_closed(self):
        g = ayllu.AylluGraph()
        with pytest.raises(ValueError, match="does not exist"):
            g.assert_capability("ghost")

    def test_re_revoke_refused_append_only(self):
        g = ayllu.AylluGraph()
        g.add_node(node("a"))
        g.revoke("a", reason="first")
        with pytest.raises(ValueError, match="append-only"):
            g.revoke("a", reason="second")

    def test_partial_cascade_only_revokes_new_nodes(self):
        g = ayllu.AylluGraph()
        chain(g, "root", "mid", "leaf")
        g.add_node(node("side"))
        g.add_edge("mid", "side")  # mid derives side as well
        g.revoke("leaf", reason="leaf-only")
        receipt = g.revoke("root", reason="root-level")
        # leaf was already revoked; the second cascade revokes the rest only.
        assert receipt["revoked"] == ["mid", "root", "side"]

    def test_revocation_records_without_erasing(self):
        g = ayllu.AylluGraph()
        chain(g, "root", "child")
        before = g.history()
        g.revoke("root", reason="gone")
        after = g.history()
        assert len(after) == len(before) + 1
        assert after[: len(before)] == before  # earlier history untouched

    def test_descendants_lists_whole_subtree(self):
        g = ayllu.AylluGraph()
        chain(g, "a", "b", "c")
        g.add_node(node("d"))
        assert g.descendants("a") == ["b", "c"]
        assert g.descendants("c") == []
        with pytest.raises(ValueError):
            g.descendants("ghost")

    def test_revoke_receipt_counts_are_measured(self):
        g = ayllu.AylluGraph()
        chain(g, "a", "b", "c")
        receipt = g.revoke("a", reason="r")
        assert receipt["counts"] == {"nodes": 3, "revokedTotal": 3}
        assert receipt["reason"] == "r"
        assert receipt["root"] == "a"


class TestInvariants:
    def test_invariants_report_fields(self):
        g = ayllu.AylluGraph()
        chain(g, "a", "b")
        g.revoke("b", reason="gone")
        report = g.invariants()
        assert report == {
            "acyclic": True,
            "nodes": 2,
            "edges": 1,
            "revoked": 1,
            "history": 4,  # add a, add b, add edge, revoke
            "appendOnly": True,
        }

    def test_invariants_fail_closed_on_corrupt_parent(self):
        g = ayllu.AylluGraph()
        chain(g, "a", "b")
        g._parents["b"].append("ghost")
        with pytest.raises(ValueError, match="missing node"):
            g.invariants()


class TestRetrieval:
    def graph(self):
        g = ayllu.AylluGraph()
        g.add_node(node("bench", text="frontier bench portability receipt"))
        g.add_node(node("review", text="continuous frontier review evidence"))
        g.add_node(node("energy", text="energy ledger table scroll"))
        g.add_edge("bench", "review")
        return g

    def test_lexical_scores_are_computed(self):
        results = self.graph().retrieve("frontier bench")
        assert [r["id"] for r in results] == ["bench", "review"]
        assert results[0]["score"] == 2
        assert results[1]["score"] == 1

    def test_deterministic_order_with_ties(self):
        g = ayllu.AylluGraph()
        g.add_node(node("b-node", text="khipu evidence"))
        g.add_node(node("a-node", text="khipu evidence"))
        results = g.retrieve("khipu")
        assert [r["id"] for r in results] == ["a-node", "b-node"]

    def test_unmatched_query_is_honestly_empty(self):
        assert self.graph().retrieve("zebra quantum") == []

    def test_empty_query_is_honestly_empty(self):
        assert self.graph().retrieve("!!!") == []

    def test_revoked_excluded_by_default(self):
        g = self.graph()
        g.revoke("bench", reason="bad receipt")
        # bench revoked; review is its descendant, so also revoked.
        assert g.retrieve("frontier bench") == []
        results = g.retrieve("frontier bench", include_revoked=True)
        assert {r["id"] for r in results} == {"bench", "review"}
        assert all(r["revoked"] is True for r in results)

    def test_neighborhood_expansion_pulls_connected_context(self):
        g = ayllu.AylluGraph()
        g.add_node(node("child", text="table scroll repair"))
        g.add_node(node("parent", text="scroll wrapper standard"))
        g.add_edge("parent", "child")
        # "table" matches only the child lexically...
        plain = g.retrieve("table")
        assert [r["id"] for r in plain] == ["child"]
        assert plain[0]["via"] == "match"
        # ...but the DAG records that parent derives child, so expansion
        # pulls the parent in as honest zero-score context, clearly marked.
        expanded = g.retrieve("table", expand_neighborhood=True)
        assert [r["id"] for r in expanded] == ["child", "parent"]
        assert expanded[0]["via"] == "match"
        assert expanded[0]["score"] == 1
        assert expanded[1]["via"] == "neighborhood"
        assert expanded[1]["score"] == 0

    def test_neighborhood_expansion_never_resurrects_revoked(self):
        g = ayllu.AylluGraph()
        g.add_node(node("parent", text="table standard"))
        g.add_node(node("child", text="table scroll repair"))
        g.add_edge("parent", "child")
        g.revoke("child", reason="bad leaf")  # child only; parent stays live
        expanded = g.retrieve("table", expand_neighborhood=True)
        assert [r["id"] for r in expanded] == ["parent"]
        assert expanded[0]["via"] == "match"
        with_revoked = g.retrieve("table", expand_neighborhood=True, include_revoked=True)
        assert {r["id"] for r in with_revoked} == {"parent", "child"}

    def test_top_k_bounds_results(self):
        g = ayllu.AylluGraph()
        for i in range(10):
            g.add_node(node(f"n{i:02d}", text="shared evidence token"))
        assert len(g.retrieve("evidence", top_k=3)) == 3
        with pytest.raises(ValueError):
            g.retrieve("evidence", top_k=0)
        with pytest.raises(ValueError):
            g.retrieve("evidence", top_k=True)

    def test_scores_carry_kind_and_digest(self):
        results = self.graph().retrieve("frontier bench")
        assert results[0]["kind"] == "receipt"
        assert results[0]["digest"] == "ab" * 32


class TestLoopPass:
    def test_pass_within_budget(self):
        g = TestRetrieval().graph()
        trace = g.build_pass_trace(["frontier bench", "energy ledger"], wall_ms=42.0, max_budget=8)
        assert trace["queries"] == 2
        assert trace["steps"] == 2
        assert trace["withinBudget"] is True
        assert trace["exit"] == "converged"
        assert trace["wallMs"] == 42.0
        assert trace["retrievalNotGeneration"] is True
        assert trace["labels"]["wallMs"] == "MEASURED"
        assert trace["labels"]["withinBudget"] == "DERIVED"
        assert trace["doctrine"] == "append-only, revocation-cascading, retrieval-not-generation"

    def test_budget_exhaustion_is_bounded(self):
        g = TestRetrieval().graph()
        queries = [f"q{i}" for i in range(10)]
        trace = g.build_pass_trace(queries, max_budget=3)
        assert trace["steps"] == 3
        assert trace["exit"] == "budgetExhausted"
        assert trace["withinBudget"] is False

    def test_unmeasured_wall_is_unavailable(self):
        g = TestRetrieval().graph()
        trace = g.build_pass_trace(["evidence"], wall_ms=None)
        assert trace["wallMs"] is None  # honest UNAVAILABLE, never invented

    def test_bad_budget_or_wall_refused(self):
        g = TestRetrieval().graph()
        for bad in (0, -1, True, "8"):
            with pytest.raises(ValueError, match="max_budget"):
                g.build_pass_trace(["q"], max_budget=bad)
        for bad in (-1, float("nan"), "fast", True):
            with pytest.raises(ValueError):
                g.build_pass_trace(["q"], wall_ms=bad)


class TestSerialization:
    def graph_with_revocation(self):
        g = ayllu.AylluGraph()
        chain(g, "root", "mid", "leaf")
        g.revoke("leaf", reason="leaf gone")
        return g

    def test_roundtrip_is_exact(self):
        g = self.graph_with_revocation()
        text = json.dumps(g.to_records())
        rebuilt = ayllu.AylluGraph.from_records(ayllu.strict_load_records(text))
        assert rebuilt.to_records() == g.to_records()

    def test_strict_load_refuses_duplicate_keys(self):
        text = '{"nodes": [], "nodes": [], "edges": [], "revoked": {}, "history": []}'
        with pytest.raises(ValueError, match="duplicate JSON key"):
            ayllu.strict_load_records(text)

    def test_strict_load_refuses_nan(self):
        text = '{"nodes": [], "edges": [], "revoked": {}, "history": [{"event": "revoke", "root": NaN}]}'
        with pytest.raises(ValueError, match="non-finite JSON constant"):
            ayllu.strict_load_records(text)

    def test_from_records_refuses_history_disagreement(self):
        g = self.graph_with_revocation()
        records = g.to_records()
        records["revoked"] = {}  # lie: history says leaf was revoked
        with pytest.raises(ValueError, match="disagree"):
            ayllu.AylluGraph.from_records(records)

    def test_from_records_refuses_forged_revocation(self):
        g = self.graph_with_revocation()
        records = g.to_records()
        records["revoked"]["mid"] = "never happened"
        with pytest.raises(ValueError, match="disagree"):
            ayllu.AylluGraph.from_records(records)

    def test_from_records_refuses_unknown_event(self):
        g = self.graph_with_revocation()
        records = g.to_records()
        records["history"].append({"event": "delete_node", "id": "root"})
        with pytest.raises(ValueError, match="unknown history event"):
            ayllu.AylluGraph.from_records(records)

    def test_from_records_replays_revocations_in_history_order(self):
        g = ayllu.AylluGraph()
        chain(g, "a", "b", "c")
        g.revoke("b", reason="mid-level")  # cascades to c
        records = g.to_records()
        # Replay must NOT re-revoke c: history order is authoritative.
        rebuilt = ayllu.AylluGraph.from_records(records)
        assert rebuilt.is_revoked("b") is True
        assert rebuilt.is_revoked("c") is True
        assert rebuilt.invariants()["revoked"] == 2


def test_labels_map_covers_every_trace_field():
    trace = TestRetrieval().graph().build_pass_trace(["evidence"])
    for field in ("queries", "results", "steps", "wallMs", "maxBudget", "withinBudget", "exit"):
        assert field in trace["labels"]
