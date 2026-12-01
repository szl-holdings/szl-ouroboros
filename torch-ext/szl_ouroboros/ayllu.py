# SPDX-License-Identifier: Apache-2.0
# © 2026 SZL Holdings · Stephen P. Lutar · ORCID 0009-0001-0110-4173
"""Ayllu Ñawpa Yachay — the community's knowledge of what came before.

Append-only evidence capability DAG with automatic descendant revocation,
fail-closed invariants, and deterministic retrieval.

============================ HONEST SCOPE BOX ============================
This is NOT a trained model. There are NO weights. It is a pure-Python,
stdlib-only module. ``RAG`` here means RETRIEVAL only — lexical scoring over
node text with optional graph-neighborhood expansion. There is NO generation,
NO model call, NO API burn: every score is computed from the supplied bytes,
and an unmatched query returns an honestly empty result. Nothing is invented.

DOCTRINE (Kimi W14 capability-DAG, banked estate-wide):
  - The graph is APPEND-ONLY. Nodes and edges are added; history is never
    rewritten and never deleted.
  - The DAG carries the enforcement teeth: revoking a capability revokes
    every descendant, transitively, in one operation. A revoked capability
    can never satisfy a check.
  - Revocation is append-only too: it records, it does not erase.
  - A cycle-creating edge is REFUSED at mutation time, not detected later.
  - Strict load refuses duplicate JSON keys and NaN/Infinity on read.
=========================================================================

Quickstart:

    from szl_ouroboros import ayllu

    graph = ayllu.AylluGraph()
    graph.add_node({"id": "cap:root", "kind": "receipt",
                    "digest": "0" * 64, "text": "frontier bench portability receipt"})
    graph.add_node({"id": "cap:child", "kind": "review",
                    "digest": "1" * 64, "text": "continuous frontier review"})
    graph.add_edge("cap:root", "cap:child")
    receipt = graph.revoke("cap:root", reason="upstream receipt invalidated")
    print(receipt["revoked"])          # both nodes — descendants follow
    print(graph.assert_capability("cap:child"))   # raises: revoked
"""
from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "AylluGraph",
    "AYLLU_DOCTRINE",
    "AYLLU_LABELS",
    "strict_load_records",
    "NODE_KEYS",
]

AYLLU_DOCTRINE = (
    "append-only, revocation-cascading, retrieval-not-generation"
)

# Per-field honesty labels — the kernel idiom, carried here.
AYLLU_LABELS: Dict[str, str] = {
    "queries": "MEASURED",
    "results": "MEASURED",
    "steps": "MEASURED",
    "wallMs": "MEASURED",       # honest None (UNAVAILABLE) when not supplied
    "maxBudget": "DECLARED",
    "withinBudget": "DERIVED",
    "exit": "REPORTED",
    "retrievalNotGeneration": "DOCTRINE",
}

NODE_KEYS = ("id", "kind", "digest", "text")
_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_PATTERN = re.compile(r"[0-9a-z]+")


def _validate_node(node: Any) -> Dict[str, str]:
    if not isinstance(node, dict):
        raise ValueError("capability node must be a dict")
    unknown = sorted(set(node) - set(NODE_KEYS))
    missing = sorted(set(NODE_KEYS) - set(node))
    if missing:
        raise ValueError(f"capability node missing required keys: {missing}")
    if unknown:
        raise ValueError(f"capability node carries unknown keys: {unknown}")
    node_id = node["id"]
    if not isinstance(node_id, str) or not node_id.strip():
        raise ValueError("capability node id must be a non-empty string")
    kind = node["kind"]
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("capability node kind must be a non-empty string")
    digest = node["digest"]
    if not isinstance(digest, str) or _DIGEST_PATTERN.fullmatch(digest) is None:
        raise ValueError("capability node digest must be a 64-hex sha256")
    text = node["text"]
    if not isinstance(text, str):
        raise ValueError("capability node text must be a string")
    return {"id": node_id, "kind": kind, "digest": digest, "text": text}


def _no_duplicate_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate JSON key {key!r} refused")
        seen[key] = value
    return seen


def _no_constants(const):
    raise ValueError(f"non-finite JSON constant {const!r} refused")


def strict_load_records(text: str) -> Dict[str, Any]:
    """Parse a serialized graph fail-closed: duplicate JSON keys and
    NaN/Infinity constants are refused, never silently coerced."""
    if not isinstance(text, str):
        raise ValueError("serialized graph must be a JSON string")
    try:
        record = json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_no_constants,
        )
    except ValueError as exc:
        raise ValueError(f"serialized graph refused: {exc}") from exc
    if not isinstance(record, dict):
        raise ValueError("serialized graph must parse to an object")
    return record


def _tokens(text: str) -> frozenset:
    return frozenset(_TOKEN_PATTERN.findall(text.lower()))


class AylluGraph:
    """Append-only evidence capability DAG.

    Nodes are capability records; an edge ``parent -> child`` records that
    the child was derived from the parent. Every mutation appends to an
    internal history that is never rewritten. Revocation cascades to all
    descendants and can never be undone.
    """

    def __init__(self) -> None:
        self._nodes: Dict[str, Dict[str, str]] = {}
        self._parents: Dict[str, List[str]] = {}   # child -> [parents]
        self._children: Dict[str, List[str]] = {}  # parent -> [children]
        self._revoked: Dict[str, str] = {}          # node -> reason
        self._events: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ #
    # Append-only construction
    # ------------------------------------------------------------------ #
    def add_node(self, node: Any) -> str:
        clean = _validate_node(node)
        node_id = clean["id"]
        if node_id in self._nodes:
            raise ValueError(f"capability id {node_id!r} already exists; append-only, never rewritten")
        self._nodes[node_id] = clean
        self._parents.setdefault(node_id, [])
        self._children.setdefault(node_id, [])
        self._events.append({"event": "add_node", "id": node_id})
        return node_id

    def add_edge(self, parent: str, child: str) -> Tuple[str, str]:
        if not isinstance(parent, str) or not isinstance(child, str):
            raise ValueError("edge endpoints must be node id strings")
        if parent not in self._nodes or child not in self._nodes:
            raise ValueError("edge endpoints must both be existing capability nodes")
        if parent == child:
            raise ValueError("self-edges are refused; a capability is not its own ancestor")
        if child in self._children.get(parent, []):
            raise ValueError(f"edge {parent!r} -> {child!r} already exists")
        if self._reaches(child, parent):
            raise ValueError(
                f"edge {parent!r} -> {child!r} refused: it would create a cycle "
                f"({child!r} already reaches {parent!r})"
            )
        self._children[parent].append(child)
        self._parents[child].append(parent)
        self._events.append({"event": "add_edge", "parent": parent, "child": child})
        return (parent, child)

    def _reaches(self, source: str, target: str) -> bool:
        # Deterministic BFS over the append-only adjacency.
        stack = [source]
        seen = set()
        while stack:
            current = stack.pop()
            if current == target:
                return True
            if current in seen:
                continue
            seen.add(current)
            stack.extend(self._children.get(current, []))
        return False

    # ------------------------------------------------------------------ #
    # Automatic descendant revocation — the enforcement teeth
    # ------------------------------------------------------------------ #
    def revoke(self, node_id: str, reason: str = "unspecified") -> Dict[str, Any]:
        if not isinstance(node_id, str) or node_id not in self._nodes:
            raise ValueError(f"revoke requires an existing capability node, got {node_id!r}")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("revoke reason must be a non-empty string")
        if node_id in self._revoked:
            raise ValueError(
                f"capability {node_id!r} is already revoked; re-assertion is refused "
                f"(revocation is append-only and cannot be undone)"
            )
        newly_revoked: List[str] = []
        stack = [node_id]
        seen = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            if current not in self._revoked:
                self._revoked[current] = reason
                newly_revoked.append(current)
            stack.extend(self._children.get(current, []))
        receipt = {
            "root": node_id,
            "revoked": sorted(newly_revoked),
            "reason": reason,
            "counts": {
                "nodes": len(self._nodes),
                "revokedTotal": len(self._revoked),
            },
        }
        self._events.append(
            {"event": "revoke", "root": node_id, "revoked": receipt["revoked"], "reason": reason}
        )
        return receipt

    def is_revoked(self, node_id: str) -> bool:
        return node_id in self._revoked

    def assert_capability(self, node_id: str) -> str:
        """Fail-closed: only a present, non-revoked capability satisfies."""
        if not isinstance(node_id, str) or node_id not in self._nodes:
            raise ValueError(f"capability {node_id!r} does not exist")
        if node_id in self._revoked:
            raise ValueError(
                f"capability {node_id!r} is revoked ({self._revoked[node_id]!r}); "
                f"a revoked capability can never satisfy a check"
            )
        return node_id

    def descendants(self, node_id: str) -> List[str]:
        if not isinstance(node_id, str) or node_id not in self._nodes:
            raise ValueError(f"descendants requires an existing capability node, got {node_id!r}")
        found: List[str] = []
        stack = [node_id]
        seen = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for child in self._children.get(current, []):
                if child not in found:
                    found.append(child)
                stack.append(child)
        return sorted(found)

    # ------------------------------------------------------------------ #
    # Fail-closed invariants
    # ------------------------------------------------------------------ #
    def invariants(self) -> Dict[str, Any]:
        """Check the DAG invariants fail-closed; a violation raises."""
        for node_id, parents in self._parents.items():
            if node_id not in self._nodes:
                raise ValueError(f"invariant violated: edge parent set names missing node {node_id!r}")
            for parent in parents:
                if parent not in self._nodes:
                    raise ValueError(f"invariant violated: edge from missing node {parent!r}")
        # Acyclicity via Kahn's algorithm over the real adjacency.
        indegree = {node_id: len(self._parents[node_id]) for node_id in self._nodes}
        ready = [node_id for node_id, degree in indegree.items() if degree == 0]
        visited = 0
        while ready:
            current = ready.pop()
            visited += 1
            for child in self._children[current]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
        if visited != len(self._nodes):
            raise ValueError("invariant violated: the graph contains a cycle")
        if len(self._nodes) != len(set(self._nodes)):
            raise ValueError("invariant violated: duplicate capability ids")
        return {
            "acyclic": True,
            "nodes": len(self._nodes),
            "edges": sum(len(children) for children in self._children.values()),
            "revoked": len(self._revoked),
            "history": len(self._events),
            "appendOnly": True,
        }

    def history(self) -> List[Dict[str, Any]]:
        """The append-only mutation trail; a copy, never the live list."""
        return [dict(event) for event in self._events]

    # ------------------------------------------------------------------ #
    # Deterministic retrieval — RAG without the G
    # ------------------------------------------------------------------ #
    def retrieve(
        self,
        query: str,
        *,
        include_revoked: bool = False,
        expand_neighborhood: bool = False,
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        """Deterministic lexical retrieval over node text.

        Scores are computed from the supplied bytes: a node scores one point
        per distinct query token its text contains. Ties break by id, so the
        order is fully deterministic. Revoked capabilities are excluded
        unless explicitly requested. Nothing is invented: unmatched queries
        return an honestly empty list. With ``expand_neighborhood`` the
        direct matches pull in their graph neighbors as context: a neighbor
        carries its own (possibly zero) lexical score and is marked
        ``via='neighborhood'`` so a reader can always tell a measured match
        from pulled-in context.
        """
        if not isinstance(query, str):
            raise ValueError("query must be a string")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k <= 0:
            raise ValueError("top_k must be a positive integer")
        query_tokens = _tokens(query)
        if not query_tokens:
            return []
        scores: Dict[str, int] = {}
        via: Dict[str, str] = {}
        for node_id, node in self._nodes.items():
            if node_id in self._revoked and not include_revoked:
                continue
            node_tokens = _tokens(node["text"])
            score = sum(1 for token in query_tokens if token in node_tokens)
            if score > 0:
                scores[node_id] = score
                via[node_id] = "match"
        if expand_neighborhood:
            for node_id in list(scores):
                neighbors = sorted(
                    set(self._parents.get(node_id, []))
                    | set(self._children.get(node_id, []))
                )
                for neighbor in neighbors:
                    if neighbor in self._revoked and not include_revoked:
                        continue
                    if neighbor in scores:
                        continue
                    neighbor_tokens = _tokens(self._nodes[neighbor]["text"])
                    neighbor_score = sum(
                        1 for token in query_tokens if token in neighbor_tokens
                    )
                    scores[neighbor] = neighbor_score
                    via[neighbor] = "neighborhood"
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:top_k]
        return [
            {
                "id": node_id,
                "kind": self._nodes[node_id]["kind"],
                "digest": self._nodes[node_id]["digest"],
                "score": score,
                "via": via.get(node_id, "match"),
                "revoked": node_id in self._revoked,
            }
            for node_id, score in ranked
        ]

    # ------------------------------------------------------------------ #
    # Bounded loop pass — the kernel's loop-tax idiom, retrieval edition
    # ------------------------------------------------------------------ #
    def build_pass_trace(
        self,
        queries: Sequence[str],
        *,
        wall_ms: Optional[float] = None,
        max_budget: int = 8,
    ) -> Dict[str, Any]:
        """One bounded, terminating, receipt-closed retrieval pass.

        ``queries`` are retrieved in order until ``max_budget`` retrievals
        have run; a query list longer than the budget exits
        ``budgetExhausted`` after exactly the budget retrievals, and
        ``withinBudget`` is True only when every query was served.
        ``wall_ms`` is MEASURED upstream and honest-UNAVAILABLE (None) when
        not supplied; it is never invented.
        """
        if isinstance(max_budget, bool) or not isinstance(max_budget, int) or max_budget <= 0:
            raise ValueError("max_budget must be a positive integer")
        if wall_ms is not None:
            if isinstance(wall_ms, bool) or not isinstance(wall_ms, (int, float)):
                raise ValueError("wall_ms must be a finite, nonnegative number or None")
            if not math.isfinite(wall_ms) or wall_ms < 0:
                raise ValueError("wall_ms must be a finite, nonnegative number or None")
        steps = 0
        results = 0
        exit_state = "converged"
        for query in queries:
            if steps >= max_budget:
                exit_state = "budgetExhausted"
                break
            if not isinstance(query, str):
                raise ValueError("each query must be a string")
            steps += 1
            results += len(self.retrieve(query))
        return {
            "queries": len(queries),
            "results": results,
            "steps": steps,
            "wallMs": wall_ms,
            "maxBudget": max_budget,
            "withinBudget": steps == len(queries),
            "exit": exit_state,
            "retrievalNotGeneration": True,
            "labels": dict(AYLLU_LABELS),
            "doctrine": AYLLU_DOCTRINE,
        }

    # ------------------------------------------------------------------ #
    # Serialization — strict on the way back in
    # ------------------------------------------------------------------ #
    def to_records(self) -> Dict[str, Any]:
        return {
            "nodes": [dict(self._nodes[node_id]) for node_id in sorted(self._nodes)],
            "edges": sorted(
                (parent, child)
                for parent, children in self._children.items()
                for child in children
            ),
            "revoked": {node_id: self._revoked[node_id] for node_id in sorted(self._revoked)},
            "history": [dict(event) for event in self._events],
        }

    @classmethod
    def from_records(cls, record: Dict[str, Any]) -> "AylluGraph":
        if not isinstance(record, dict):
            raise ValueError("graph records must be a dict")
        expected = {"nodes", "edges", "revoked", "history"}
        unknown = sorted(set(record) - expected)
        missing = sorted(expected - set(record))
        if missing:
            raise ValueError(f"graph records missing required keys: {missing}")
        if unknown:
            raise ValueError(f"graph records carry unknown keys: {unknown}")
        nodes_by_id: Dict[str, Dict[str, str]] = {}
        for node in record["nodes"]:
            clean = _validate_node(node)
            if clean["id"] in nodes_by_id:
                raise ValueError(f"duplicate capability id {clean['id']!r} in records")
            nodes_by_id[clean["id"]] = clean
        if not isinstance(record["history"], list):
            raise ValueError("history records must be a list of events")
        graph = cls()
        for event in record["history"]:
            if not isinstance(event, dict) or "event" not in event:
                raise ValueError("each history record must be an event dict")
            kind = event["event"]
            if kind == "add_node":
                if event.get("id") not in nodes_by_id:
                    raise ValueError(f"history add_node names node absent from records: {event.get('id')!r}")
                graph.add_node(nodes_by_id[event["id"]])
            elif kind == "add_edge":
                graph.add_edge(event.get("parent"), event.get("child"))
            elif kind == "revoke":
                graph.revoke(event.get("root"), reason=event.get("reason", "unspecified"))
            else:
                raise ValueError(f"unknown history event {kind!r}")
        if set(nodes_by_id) != set(graph._nodes):
            raise ValueError("node records disagree with the append-only history")
        revoked = record["revoked"]
        if not isinstance(revoked, dict):
            raise ValueError("revoked records must be a dict of node id -> reason")
        if graph._revoked != dict(revoked):
            raise ValueError("revoked records disagree with the append-only history")
        # The edge records must also agree with the replayed history.
        recorded_edges = sorted(
            (edge[0], edge[1])
            for edge in record["edges"]
            if isinstance(edge, (list, tuple)) and len(edge) == 2
        )
        if len(recorded_edges) != len(record["edges"]):
            raise ValueError("each edge record must be a [parent, child] pair")
        if recorded_edges != sorted(
            (parent, child)
            for parent, children in graph._children.items()
            for child in children
        ):
            raise ValueError("edge records disagree with the append-only history")
        return graph
