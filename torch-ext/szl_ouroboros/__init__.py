# SPDX-License-Identifier: Apache-2.0
# © 2026 SZL Holdings · Stephen P. Lutar · ORCID 0009-0001-0110-4173
"""szl_ouroboros — bounded-loop trace + loop-tax accounting, honestly labelled.

============================ HONEST SCOPE BOX ============================
This is NOT a trained model. There are NO weights (.safetensors/.bin/.pt/.gguf).
It is a pure-Python, stdlib-only governance kernel that reconstructs the a11oy
agent-loop trace and its LOOP-TAX decomposition from a run's provider-attempt
windows. `get_kernel`-discoverable purely so the family loads the same way; it
uses no tensors. Prefix accounting also derives ratios and an expected
token count under independent draft acceptance.

WHAT IS MEASURED vs DERIVED (mirrors backbone.ts LOOP_TIMING_BASIS, verbatim
carried on every trace):
  - modelMs         = MEASURED — Σ of every provider-attempt wall window
                      (network + provider time, success AND failed hops).
  - peakAttemptMs   = MEASURED — the single slowest attempt window observed.
  - overheadMs      = DERIVED  — max(0, runWall − modelMs): everything Alloy
                      itself did around the model calls; NOT pure CPU time.
  - serializationTaxMs = DERIVED — max(0, modelMs − peak): a COUNTERFACTUAL
                      (what a perfectly-parallel loop could save), NEVER a
                      realized saving. Alloy's loop is strictly sequential.
  - deadHopMs       = DERIVED — Σ of failed-attempt windows BEFORE the served
                      hop (the upper bound speculative warming could hide).
                      Alloy does NOT prefetch.

Wall time and each attempt window are MEASURED upstream; the SPLIT is honest
arithmetic on those measurements — never a new claim. Demo runs make no model
call, so modelMs / peak / deadHop are honestly 0.

LOOP_DOCTRINE = "bounded, terminating, receipt-closed" — the Ouroboros closes
on its own tail. `receiptsInEqOut` is a DOCTRINE invariant (one receipt trail
in, one out), NOT a mathematical proof; it is labelled as such. This kernel
does not touch Λ, which stays Conjecture 1.
=========================================================================

Quickstart:

    from kernels import get_kernel
    ou = get_kernel("SZLHOLDINGS/szl-ouroboros", version=1, trust_remote_code=True)

    attempts = [
        {"provider": "sovereign", "model": "own-metal", "ok": False, "latency_ms": 220, "node": "tower"},
        {"provider": "sovereign", "model": "own-metal", "ok": True,  "latency_ms": 900, "node": "laptop"},
    ]
    trace = ou.build_loop_trace(attempts, wall_ms=1300, exit="converged", max_budget=4)
    print(trace["modelMs"], trace["overheadMs"], trace["deadHopMs"])   # 1120 180 220
    print(ou.explain(trace["labels"]))     # per-field MEASURED/DERIVED provenance
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

__all__ = [
    "build_loop_trace",
    "loop_tax",
    "sum_attempt_ms",
    "peak_attempt_ms",
    "dead_hop_ms",
    "classify_exit",
    "explain",
    "selfcheck",
    "prefix_spec_accounting",
    "expected_tokens_per_step",
    "PREFIX_SPEC_FIELDS",
    "LOOP_DOCTRINE",
    "LOOP_TIMING_BASIS",
    "LOOP_EXITS",
    "MAX_ALTERNATES",
    "LABELS",
    "PROVENANCE",
    "DOCTRINE_FOOTER",
    "__version__",
]

__version__ = "0.1.0"

# Verbatim from artifacts/api-server/src/lib/backbone.ts.
LOOP_DOCTRINE = "bounded, terminating, receipt-closed"

LOOP_TIMING_BASIS = (
    "modelMs = MEASURED Σ provider-attempt wall windows (network + provider time, "
    "not pure compute); overheadMs = DERIVED (run wall − modelMs): Alloy's own "
    "orchestration around the model calls, incl. energy-meter samples and any "
    "self-verification pass. peakAttemptMs = MEASURED max single attempt window "
    "(peak-vs-sum, AirLLM ingest); serializationTaxMs = DERIVED (modelMs − peak), "
    "a counterfactual never a realized saving; deadHopMs = DERIVED Σ failed-attempt "
    "windows before the served hop — Alloy does NOT prefetch. Demo runs have no "
    "model window."
)

# LoopExit union from backbone.ts.
LOOP_EXITS = ("converged", "budgetExhausted", "aborted", "error")

# Bounded budget: at most 1 primary + MAX_ALTERNATES fallbacks per provider,
# but the real per-run ceiling is targets.length (multi-node sovereign expands).
MAX_ALTERNATES = 2

# Per-field honesty labels — the whole point of this kernel.
LABELS: Dict[str, str] = {
    "modelMs": "MEASURED",
    "peakAttemptMs": "MEASURED",
    "overheadMs": "DERIVED",
    "serializationTaxMs": "DERIVED",
    "deadHopMs": "DERIVED",
    "steps": "MEASURED",
    "maxBudget": "DECLARED",
    "exit": "REPORTED",
    "receiptsInEqOut": "DOCTRINE",
    "wallMs": "MEASURED",
}

PROVENANCE = {
    "mirrors": "a11oy backbone loop tax (artifacts/api-server/src/lib/backbone.ts buildLoopTrace)",
    "timing_basis_ingest": "NVIDIA Vera (sequential agent loop) + AirLLM (peak-vs-sum)",
    "lambda_status": "Conjecture 1 (open) — untouched by loop-tax accounting",
    "trained_weights_present": False,
}

DOCTRINE_FOOTER = (
    "SZL Holdings · Ouroboros = bounded, terminating, receipt-closed · modelMs/peak "
    "MEASURED, the rest DERIVED · serializationTax is a counterfactual, never a saving "
    "· Λ untouched = Conjecture 1 · honesty over checklist"
)


# --------------------------------------------------------------------------- #
# Core windows — EXACTLY mirror backbone.ts sumAttemptMs/peakAttemptMs/deadHopMs
# --------------------------------------------------------------------------- #
def _milliseconds(value: Any, field: str) -> float:
    """Admit observed durations without coercing booleans or numeric text."""
    message = f"{field} must be a finite, nonnegative int or float"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(message)
    try:
        duration = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(message) from exc
    if not math.isfinite(duration) or duration < 0:
        raise ValueError(message)
    return duration


def _lat(attempt: Dict[str, Any]) -> float:
    v = attempt.get("latency_ms")
    if v is None:
        raise ValueError("each attempt must carry a MEASURED latency_ms window")
    return _milliseconds(v, "latency_ms")


def _finite_total(total: float) -> float:
    if not math.isfinite(total):
        raise ValueError("latency_ms sum must remain finite")
    return total


def sum_attempt_ms(attempts: Sequence[Dict[str, Any]]) -> float:
    """MEASURED model window: Σ of every attempt's wall window (success AND
    failed — a failed provider call still occupied the loop)."""
    return _finite_total(sum(_lat(a) for a in attempts))


def peak_attempt_ms(attempts: Sequence[Dict[str, Any]]) -> float:
    """MEASURED slowest single hop; 0 when there were no attempts (demo run —
    no model call, honestly no peak)."""
    return max((_lat(a) for a in attempts), default=0.0)


def dead_hop_ms(attempts: Sequence[Dict[str, Any]]) -> float:
    """DERIVED Σ of failed-attempt windows BEFORE the served one. Attempts are
    in loop order; everything before the first ok row is a dead hop. When
    nothing served, every hop was dead. Never counts the serving attempt."""
    acc = 0.0
    for a in attempts:
        if a.get("ok"):
            break
        acc += _lat(a)
    return _finite_total(acc)


def classify_exit(
    attempts: Sequence[Dict[str, Any]],
    max_budget: int,
    aborted: bool = False,
) -> str:
    """Honest exit classification from the attempt trace:
      - aborted=True → 'aborted' (caller signalled a hard stop).
      - any served (ok) hop → 'converged'.
      - no served hop and every one of max_budget targets was tried → 'budgetExhausted'.
      - no served hop with budget remaining → 'error' (all reached targets failed early).
    """
    if aborted:
        return "aborted"
    if any(a.get("ok") for a in attempts):
        return "converged"
    if len(attempts) >= max_budget:
        return "budgetExhausted"
    return "error"


# --------------------------------------------------------------------------- #
# Loop-tax accounting                                                          #
# --------------------------------------------------------------------------- #
def loop_tax(
    attempts: Sequence[Dict[str, Any]],
    wall_ms: Optional[float],
) -> Dict[str, Any]:
    """Decompose a run's timing into the honest MEASURED/DERIVED loop-tax split.

    Durations must be finite, nonnegative int/float values (not booleans or
    numeric strings). Invalid windows and overflowing sums raise ValueError.
    `wall_ms=None` → the run wall was not measured, so overheadMs is UNAVAILABLE
    (never fabricated); the peak/serialization/deadHop split still holds because
    it needs only the attempt windows.
    """
    attempts = list(attempts)
    model_ms = sum_attempt_ms(attempts)
    peak = peak_attempt_ms(attempts)
    serialization_tax = max(0.0, model_ms - peak)
    dead_hop = dead_hop_ms(attempts)
    if wall_ms is None:
        overhead: Optional[float] = None
        overhead_label = "UNAVAILABLE"
        wall_lt_model = None
    else:
        wall_ms = _milliseconds(wall_ms, "wall_ms")
        overhead = max(0.0, wall_ms - model_ms)
        overhead_label = "DERIVED"
        # Honest flag: sequential loop ⇒ wall should be ≥ modelMs; a smaller
        # wall means a measurement inconsistency (surfaced, not hidden).
        wall_lt_model = wall_ms + 1e-9 < model_ms
    return {
        "modelMs": model_ms,
        "peakAttemptMs": peak,
        "serializationTaxMs": serialization_tax,
        "deadHopMs": dead_hop,
        "overheadMs": overhead,
        "wallMs": wall_ms,
        "attemptCount": len(attempts),
        "servedHopIndex": next(
            (i for i, a in enumerate(attempts) if a.get("ok")), None
        ),
        "wallLessThanModel": wall_lt_model,
        "labels": {
            "modelMs": "MEASURED",
            "peakAttemptMs": "MEASURED",
            "serializationTaxMs": "DERIVED (counterfactual — never a realized saving)",
            "deadHopMs": "DERIVED (no prefetch — upper bound only)",
            "overheadMs": overhead_label,
            "wallMs": "MEASURED" if wall_ms is not None else "UNAVAILABLE",
        },
        "timingBasis": LOOP_TIMING_BASIS,
    }


def build_loop_trace(
    attempts: Sequence[Dict[str, Any]],
    wall_ms: Optional[float],
    exit: Optional[str] = None,
    max_budget: Optional[int] = None,
    steps: Optional[int] = None,
    aborted: bool = False,
    trace_labels: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Reconstruct the full LoopTrace (mirror of backbone.ts buildLoopTrace) with
    the loop-tax split and honesty labels attached.

    - `steps=None` defaults to the number of attempts (each attempt is a loop hop).
    - `max_budget=None` defaults to len(attempts) (unknown ceiling ⇒ report the
      hops actually taken; never invent a larger budget).
    - `exit=None` is classified honestly from the trace via classify_exit.
    - `withinBudget` surfaces the bounded-loop guarantee (steps ≤ maxBudget); a
      False here is a real bound VIOLATION, never silently clamped.
    """
    attempts = list(attempts)
    n = len(attempts)
    steps = n if steps is None else int(steps)
    max_budget = n if max_budget is None else int(max_budget)
    if exit is None:
        exit = classify_exit(attempts, max_budget, aborted=aborted)
    if exit not in LOOP_EXITS:
        raise ValueError(f"exit must be one of {LOOP_EXITS}, got {exit!r}")
    tax = loop_tax(attempts, wall_ms)
    within_budget = steps <= max_budget
    trace: List[Dict[str, Any]]
    if trace_labels is not None:
        trace = [{"n": i + 1, "label": lbl} for i, lbl in enumerate(trace_labels)]
    else:
        trace = [
            {
                "n": i + 1,
                "provider": a.get("provider"),
                "model": a.get("model"),
                "node": a.get("node"),
                "ok": bool(a.get("ok")),
                "latencyMs": _lat(a),
                "latencyLabel": "MEASURED",
            }
            for i, a in enumerate(attempts)
        ]
    return {
        "steps": steps,
        "maxBudget": max_budget,
        "withinBudget": within_budget,
        "boundedDoctrine": "steps ≤ maxBudget (bounded, terminating)",
        "exit": exit,
        "trace": trace,
        "doctrine": LOOP_DOCTRINE,
        "receiptsInEqOut": True,
        "receiptsInEqOutBasis": "DOCTRINE invariant (one receipt trail in, one out) — NOT a mathematical proof",
        "modelMs": tax["modelMs"],
        "overheadMs": tax["overheadMs"],
        "peakAttemptMs": tax["peakAttemptMs"],
        "serializationTaxMs": tax["serializationTaxMs"],
        "deadHopMs": tax["deadHopMs"],
        "wallMs": tax["wallMs"],
        "servedHopIndex": tax["servedHopIndex"],
        "wallLessThanModel": tax["wallLessThanModel"],
        "labels": dict(LABELS),
        "timingBasis": LOOP_TIMING_BASIS,
    }


def explain(labels: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Human-readable provenance for each loop-tax field (MEASURED vs DERIVED)."""
    base = {
        "modelMs": "MEASURED — Σ provider-attempt wall windows (network + provider time, not pure compute)",
        "peakAttemptMs": "MEASURED — the single slowest attempt window observed",
        "overheadMs": "DERIVED — max(0, runWall − modelMs); Alloy's own orchestration, NOT pure CPU time",
        "serializationTaxMs": "DERIVED — max(0, modelMs − peak); a COUNTERFACTUAL, never a realized saving",
        "deadHopMs": "DERIVED — Σ failed windows before the served hop; no prefetch, upper bound only",
        "receiptsInEqOut": "DOCTRINE invariant — one receipt trail in, one out; NOT a proof",
        "exit": "REPORTED — converged / budgetExhausted / aborted / error",
        "maxBudget": "DECLARED — per-run attempt ceiling (targets.length); steps ≤ maxBudget is the bound",
    }
    if labels:
        base = {**base, **{k: f"{v}" for k, v in labels.items() if k not in base}}
    return base


def selfcheck() -> Dict[str, Any]:
    """One-shot CPU health check: build a trace with a known dead hop and verify
    the MEASURED/DERIVED arithmetic (falsifiable — wrong math would flip these).
    Does NOT touch Λ (Conjecture 1)."""
    attempts = [
        {"provider": "sovereign", "model": "m", "ok": False, "latency_ms": 220, "node": "tower"},
        {"provider": "sovereign", "model": "m", "ok": True, "latency_ms": 900, "node": "laptop"},
    ]
    t = build_loop_trace(attempts, wall_ms=1300, exit="converged", max_budget=4)
    return {
        "version": __version__,
        "doctrine": LOOP_DOCTRINE,
        "modelMs": t["modelMs"],  # 1120 MEASURED
        "peakAttemptMs": t["peakAttemptMs"],  # 900 MEASURED
        "overheadMs": t["overheadMs"],  # 180 DERIVED (1300-1120)
        "serializationTaxMs": t["serializationTaxMs"],  # 220 DERIVED (1120-900)
        "deadHopMs": t["deadHopMs"],  # 220 DERIVED (first failed hop)
        "withinBudget": t["withinBudget"],  # True (2 <= 4)
        "arithmetic_ok": (
            t["modelMs"] == 1120
            and t["overheadMs"] == 180
            and t["serializationTaxMs"] == 220
            and t["deadHopMs"] == 220
        ),
        "lambda_status": "Conjecture 1 (open) — untouched by loop-tax accounting",
    }


# --------------------------------------------------------------------------- #
# Prefix-reuse and speculative-acceptance accounting (DERIVED, fail closed)     #
# --------------------------------------------------------------------------- #
PREFIX_SPEC_FIELDS = (
    "prefix_hit_tokens",
    "prompt_tokens",
    "draft_accepted",
    "draft_proposed",
    "queue_ms",
    "prefill_ms",
    "decode_ms",
)
_MAX_TOKENS = 10**9


def _token_count(value: Any, field: str) -> int:
    """Admit token counts as nonnegative ints only (no bools, floats or text)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_TOKENS:
        raise ValueError(f"{field} must be an int between 0 and {_MAX_TOKENS}")
    return value


def _optional_ms(attempt: Dict[str, Any], field: str) -> Optional[float]:
    if field not in attempt or attempt[field] is None:
        return None
    return _milliseconds(attempt[field], field)


def _attempt_prefix(attempt: Dict[str, Any]) -> tuple[Optional[int], Optional[int]]:
    hit = attempt.get("prefix_hit_tokens")
    prompt = attempt.get("prompt_tokens")
    hit = None if hit is None else _token_count(hit, "prefix_hit_tokens")
    prompt = None if prompt is None else _token_count(prompt, "prompt_tokens")
    if hit is not None and prompt is not None and hit > prompt:
        raise ValueError("prefix_hit_tokens must not exceed prompt_tokens")
    return hit, prompt


def _attempt_draft(attempt: Dict[str, Any]) -> tuple[Optional[int], Optional[int]]:
    acc = attempt.get("draft_accepted")
    prop = attempt.get("draft_proposed")
    acc = None if acc is None else _token_count(acc, "draft_accepted")
    prop = None if prop is None else _token_count(prop, "draft_proposed")
    if acc is not None and prop is not None and acc > prop:
        raise ValueError("draft_accepted must not exceed draft_proposed")
    return acc, prop


def expected_tokens_per_step(alpha_acc: float, draft_length: int) -> float:
    """DERIVED E_k = (1 - alpha^(k+1)) / (1 - alpha) under i.i.d. acceptance.

    E_k = k + 1 when alpha == 1 (the geometric sum's removable singularity).
    This is an expectation under an assumption, never a measured speedup.
    """
    if isinstance(alpha_acc, bool) or not isinstance(alpha_acc, (int, float)):
        raise ValueError("alpha_acc must be a finite number in [0, 1]")
    try:
        alpha = float(alpha_acc)
    except OverflowError as exc:
        raise ValueError("alpha_acc must be a finite number in [0, 1]") from exc
    if not math.isfinite(alpha) or not 0.0 <= alpha <= 1.0:
        raise ValueError("alpha_acc must be a finite number in [0, 1]")
    if isinstance(draft_length, bool) or not isinstance(draft_length, int) or draft_length < 0:
        raise ValueError("draft_length must be a nonnegative int")
    if draft_length == 0 or alpha == 0.0:
        return 1.0
    n = draft_length + 1
    if alpha == 1.0:
        try:
            return float(n)
        except OverflowError as exc:
            raise ValueError("expected tokens per step must be finite") from exc
    gap = 1.0 - alpha
    # For binary64 alpha < 1, gap >= 2**-53. Beyond this point the
    # omitted power is below exp(-128), even for the largest such alpha.
    if n >= 2**60:
        return 1.0 / gap
    if alpha <= 0.5:
        return (1.0 - alpha**n) / gap
    # Only the numerator needs compensation near perfect acceptance.
    return -math.expm1(n * math.log1p(-gap)) / gap


def prefix_spec_accounting(
    attempts: Sequence[Dict[str, Any]],
    draft_length: Optional[int] = None,
) -> Dict[str, Any]:
    """DERIVED prefix-reuse and speculative-acceptance accounting over attempts.

    Optional per-attempt fields: prefix_hit_tokens, prompt_tokens,
    draft_accepted, draft_proposed, queue_ms, prefill_ms, decode_ms.

      - prefixReuseRatio = Σ prefix_hit_tokens / Σ prompt_tokens
      - acceptanceRate   = Σ draft_accepted / Σ draft_proposed
      - expectedTokensPerStep = E_k at acceptanceRate for draft_length k

    A ratio is computed only when EVERY attempt carries both of its fields;
    otherwise it is None and labelled UNAVAILABLE (a missing observation is
    never counted as 0). Ratios outside [0, 1] (hit > prompt, accepted >
    proposed), negative, non-finite, boolean or non-integer counts raise
    ValueError instead of being clamped. A zero denominator is UNAVAILABLE.
    With no attempts every derived value is UNAVAILABLE. Existing loop-tax
    fields are not read or modified here.
    """
    attempts = list(attempts)
    for a in attempts:
        if not isinstance(a, dict):
            raise ValueError("each attempt must be a dict")
    if draft_length is not None and (
        isinstance(draft_length, bool) or not isinstance(draft_length, int) or draft_length < 0
    ):
        raise ValueError("draft_length must be a nonnegative int")

    prefix_rows = [_attempt_prefix(a) for a in attempts]
    draft_rows = [_attempt_draft(a) for a in attempts]

    reasons: Dict[str, str] = {}
    if not attempts:
        hit_sum = prompt_sum = None
        r_prefix = None
        reasons["prefixReuseRatio"] = "NO_ATTEMPTS"
    elif any(h is None or p is None for h, p in prefix_rows):
        hit_sum = prompt_sum = None
        r_prefix = None
        reasons["prefixReuseRatio"] = "PREFIX_FIELDS_MISSING"
    else:
        hit_sum = sum(h for h, _ in prefix_rows)
        prompt_sum = sum(p for _, p in prefix_rows)
        if prompt_sum == 0:
            r_prefix = None
            reasons["prefixReuseRatio"] = "ZERO_PROMPT_TOKENS"
        else:
            r_prefix = hit_sum / prompt_sum

    if not attempts:
        acc_sum = prop_sum = None
        alpha = None
        reasons["acceptanceRate"] = "NO_ATTEMPTS"
    elif any(c is None or d is None for c, d in draft_rows):
        acc_sum = prop_sum = None
        alpha = None
        reasons["acceptanceRate"] = "DRAFT_FIELDS_MISSING"
    else:
        acc_sum = sum(c for c, _ in draft_rows)
        prop_sum = sum(d for _, d in draft_rows)
        if prop_sum == 0:
            alpha = None
            reasons["acceptanceRate"] = "ZERO_DRAFT_PROPOSED"
        else:
            alpha = acc_sum / prop_sum

    if alpha is None:
        e_k = None
        reasons["expectedTokensPerStep"] = "ACCEPTANCE_RATE_UNAVAILABLE"
    elif draft_length is None:
        e_k = None
        reasons["expectedTokensPerStep"] = "DRAFT_LENGTH_NOT_DECLARED"
    else:
        e_k = expected_tokens_per_step(alpha, draft_length)

    timing: Dict[str, Any] = {}
    timing_labels: Dict[str, str] = {}
    for field in ("queue_ms", "prefill_ms", "decode_ms"):
        vals = [_optional_ms(a, field) for a in attempts]
        key = {"queue_ms": "queueMs", "prefill_ms": "prefillMs", "decode_ms": "decodeMs"}[field]
        if attempts and all(v is not None for v in vals):
            timing[key] = _finite_total(sum(vals))
            timing_labels[key] = "MEASURED (Σ per-attempt " + field + ")"
        else:
            timing[key] = None
            timing_labels[key] = "UNAVAILABLE"
            reasons[key] = "NO_ATTEMPTS" if not attempts else field.upper() + "_MISSING"

    return {
        "attemptCount": len(attempts),
        "prefixHitTokens": hit_sum,
        "promptTokens": prompt_sum,
        "prefixReuseRatio": r_prefix,
        "draftAccepted": acc_sum,
        "draftProposed": prop_sum,
        "acceptanceRate": alpha,
        "draftLength": draft_length,
        "expectedTokensPerStep": e_k,
        **timing,
        "labels": {
            "prefixHitTokens": "MEASURED" if hit_sum is not None else "UNAVAILABLE",
            "promptTokens": "MEASURED" if prompt_sum is not None else "UNAVAILABLE",
            "prefixReuseRatio": "DERIVED" if r_prefix is not None else "UNAVAILABLE",
            "draftAccepted": "MEASURED" if acc_sum is not None else "UNAVAILABLE",
            "draftProposed": "MEASURED" if prop_sum is not None else "UNAVAILABLE",
            "acceptanceRate": "DERIVED" if alpha is not None else "UNAVAILABLE",
            "expectedTokensPerStep": "DERIVED" if e_k is not None else "UNAVAILABLE",
            **timing_labels,
        },
        "unavailableReasons": reasons,
        "basis": (
            "prefixReuseRatio and acceptanceRate are DERIVED ratios of summed MEASURED "
            "counts; expectedTokensPerStep assumes i.i.d. per-token draft acceptance "
            "(Leviathan et al.). None of these is a measured speedup, and this kernel "
            "does not schedule a GPU."
        ),
    }
