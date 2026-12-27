# SPDX-License-Identifier: Apache-2.0
"""Smoke hook for hf-kernel-publish (szl-ouroboros).

`smoke(kernel)` receives the module that the `kernels` loader imported, from a local
build (check-local) or from the Hub (verify). Raise, or return False, to fail the run.
CPU-only, deterministic, stdlib arithmetic. The result's repr is written to the receipt.
"""
from __future__ import annotations


def _accounting_smoke(kernel):
    import math

    fields = {"prefix_hit_tokens", "prompt_tokens", "draft_accepted", "draft_proposed"}
    if not fields.issubset(kernel.PREFIX_SPEC_FIELDS):
        raise AssertionError("incomplete prefix and speculative accounting schema")
    row = dict(prefix_hit_tokens=30, prompt_tokens=100, draft_accepted=8, draft_proposed=10)
    data = kernel.prefix_spec_accounting([row], draft_length=4)
    expected = {"prefixReuseRatio": 0.3, "acceptanceRate": 0.8, "expectedTokensPerStep": 3.3616}
    for key, value in expected.items():
        if data["labels"][key] != "DERIVED" or not math.isclose(data[key], value, abs_tol=1e-12):
            raise AssertionError(f"incorrect accounting for {key}")
    if kernel.expected_tokens_per_step(1.0, 4) != 5.0:
        raise AssertionError("acceptance rate one must return k + 1")
    missing = kernel.prefix_spec_accounting([{}], draft_length=4)
    if any(missing[k] is not None or missing["labels"][k] != "UNAVAILABLE" for k in expected):
        raise AssertionError("missing counters must remain unavailable")
    try:
        kernel.prefix_spec_accounting([dict(row, draft_accepted=11)], draft_length=4)
    except ValueError:
        return
    raise AssertionError("accepted count above proposed count must be rejected")


def smoke(kernel):
    check = kernel.selfcheck()
    if check.get("arithmetic_ok") is not True or check.get("withinBudget") is not True:
        raise AssertionError(f"selfcheck failed: {check}")
    attempts = [
        {"provider": "sovereign", "model": "m", "ok": False, "latency_ms": 220, "node": "tower"},
        {"provider": "sovereign", "model": "m", "ok": True, "latency_ms": 900, "node": "laptop"},
    ]
    trace = kernel.build_loop_trace(attempts, wall_ms=1300, max_budget=4)
    expected = {"modelMs": 1120.0, "overheadMs": 180.0, "peakAttemptMs": 900.0,
                "serializationTaxMs": 220.0, "deadHopMs": 220.0, "exit": "converged",
                "withinBudget": True, "servedHopIndex": 1}
    got = {key: trace[key] for key in expected}
    if got != expected:
        raise AssertionError(f"loop trace arithmetic differs: {got} != {expected}")
    unmeasured = kernel.loop_tax(attempts, wall_ms=None)
    if unmeasured["overheadMs"] is not None or unmeasured["labels"]["overheadMs"] != "UNAVAILABLE":
        raise AssertionError("an unmeasured wall must leave overheadMs UNAVAILABLE")
    _accounting_smoke(kernel)
    return {"version": check["version"], "doctrine": check["doctrine"], "accounting_ok": True, **got}
