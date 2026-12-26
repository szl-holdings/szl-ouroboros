"""Prefix-reuse and speculative-acceptance accounting: DERIVED, fail closed."""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "torch-ext"))

import szl_ouroboros as ou  # noqa: E402


def _full(**over):
    row = {
        "provider": "sovereign", "model": "m", "ok": True, "latency_ms": 900,
        "prefix_hit_tokens": 30, "prompt_tokens": 100,
        "draft_accepted": 8, "draft_proposed": 10,
        "queue_ms": 5, "prefill_ms": 40, "decode_ms": 300,
    }
    row.update(over)
    return row


def test_checked_example_alpha_and_expected_tokens():
    r = ou.prefix_spec_accounting([_full()], draft_length=4)
    assert r["acceptanceRate"] == 0.8
    assert r["expectedTokensPerStep"] == pytest.approx(3.3616)
    assert r["prefixReuseRatio"] == pytest.approx(0.3)
    assert r["labels"]["acceptanceRate"] == "DERIVED"
    assert r["labels"]["expectedTokensPerStep"] == "DERIVED"
    assert r["labels"]["prefixReuseRatio"] == "DERIVED"


def test_ratios_are_sums_over_sums_not_mean_of_ratios():
    rows = [
        _full(prefix_hit_tokens=0, prompt_tokens=10, draft_accepted=1, draft_proposed=1),
        _full(prefix_hit_tokens=90, prompt_tokens=90, draft_accepted=0, draft_proposed=9),
    ]
    r = ou.prefix_spec_accounting(rows, draft_length=2)
    assert r["prefixReuseRatio"] == pytest.approx(90 / 100)
    assert r["acceptanceRate"] == pytest.approx(1 / 10)


def test_alpha_one_gives_k_plus_one():
    r = ou.prefix_spec_accounting([_full(draft_accepted=10, draft_proposed=10)], draft_length=4)
    assert r["acceptanceRate"] == 1.0
    assert r["expectedTokensPerStep"] == 5.0
    assert ou.expected_tokens_per_step(1.0, 0) == 1.0


def test_alpha_zero_gives_one_token_per_step():
    r = ou.prefix_spec_accounting([_full(draft_accepted=0, draft_proposed=10)], draft_length=7)
    assert r["expectedTokensPerStep"] == 1.0


@pytest.mark.parametrize("missing", ["prefix_hit_tokens", "prompt_tokens"])
def test_missing_prefix_field_is_unavailable_never_zero(missing):
    row = _full()
    del row[missing]
    r = ou.prefix_spec_accounting([_full(), row], draft_length=4)
    assert r["prefixReuseRatio"] is None
    assert r["labels"]["prefixReuseRatio"] == "UNAVAILABLE"
    assert r["unavailableReasons"]["prefixReuseRatio"] == "PREFIX_FIELDS_MISSING"
    # Draft accounting is independent and still derived.
    assert r["acceptanceRate"] == 0.8


@pytest.mark.parametrize("missing", ["draft_accepted", "draft_proposed"])
def test_missing_draft_field_is_unavailable(missing):
    row = _full()
    row[missing] = None
    r = ou.prefix_spec_accounting([row], draft_length=4)
    assert r["acceptanceRate"] is None
    assert r["expectedTokensPerStep"] is None
    assert r["labels"]["expectedTokensPerStep"] == "UNAVAILABLE"
    assert r["unavailableReasons"]["acceptanceRate"] == "DRAFT_FIELDS_MISSING"


def test_zero_denominators_are_unavailable():
    r = ou.prefix_spec_accounting([_full(prefix_hit_tokens=0, prompt_tokens=0)], draft_length=1)
    assert r["prefixReuseRatio"] is None
    assert r["unavailableReasons"]["prefixReuseRatio"] == "ZERO_PROMPT_TOKENS"
    r = ou.prefix_spec_accounting([_full(draft_accepted=0, draft_proposed=0)], draft_length=1)
    assert r["acceptanceRate"] is None
    assert r["expectedTokensPerStep"] is None
    assert r["unavailableReasons"]["acceptanceRate"] == "ZERO_DRAFT_PROPOSED"


def test_no_attempts_is_unavailable():
    r = ou.prefix_spec_accounting([], draft_length=3)
    assert r["prefixReuseRatio"] is None and r["acceptanceRate"] is None
    assert r["unavailableReasons"]["prefixReuseRatio"] == "NO_ATTEMPTS"


def test_undeclared_draft_length_leaves_expectation_unavailable():
    r = ou.prefix_spec_accounting([_full()])
    assert r["acceptanceRate"] == 0.8
    assert r["expectedTokensPerStep"] is None
    assert r["unavailableReasons"]["expectedTokensPerStep"] == "DRAFT_LENGTH_NOT_DECLARED"


@pytest.mark.parametrize(
    "over",
    [
        {"prefix_hit_tokens": 101},
        {"draft_accepted": 11},
        {"prompt_tokens": -1},
        {"draft_proposed": -3},
        {"prefix_hit_tokens": True},
        {"prompt_tokens": 100.0},
        {"draft_accepted": "8"},
        {"draft_proposed": math.inf},
        {"queue_ms": -1},
        {"prefill_ms": math.nan},
        {"decode_ms": True},
    ],
)
def test_out_of_range_or_malformed_values_are_rejected_not_clamped(over):
    with pytest.raises(ValueError):
        ou.prefix_spec_accounting([_full(**over)], draft_length=4)


@pytest.mark.parametrize("bad_k", [-1, 1.5, True, "4"])
def test_bad_draft_length_rejected(bad_k):
    with pytest.raises(ValueError):
        ou.prefix_spec_accounting([_full()], draft_length=bad_k)


@pytest.mark.parametrize("bad_alpha", [-0.1, 1.1, math.nan, math.inf, True, None, 10**1000])
def test_expected_tokens_rejects_bad_alpha(bad_alpha):
    with pytest.raises(ValueError):
        ou.expected_tokens_per_step(bad_alpha, 4)


def test_timing_fields_sum_when_complete_else_unavailable():
    r = ou.prefix_spec_accounting([_full(), _full(queue_ms=7)])
    assert r["queueMs"] == 12 and r["prefillMs"] == 80 and r["decodeMs"] == 600
    row = _full()
    del row["decode_ms"]
    r = ou.prefix_spec_accounting([_full(), row])
    assert r["decodeMs"] is None
    assert r["labels"]["decodeMs"] == "UNAVAILABLE"
    assert r["queueMs"] == 10


def test_existing_loop_tax_semantics_unchanged():
    attempts = [
        {"provider": "sovereign", "model": "m", "ok": False, "latency_ms": 220, "node": "tower"},
        {"provider": "sovereign", "model": "m", "ok": True, "latency_ms": 900, "node": "laptop"},
    ]
    t = ou.build_loop_trace(attempts, wall_ms=1300, exit="converged", max_budget=4)
    assert (t["modelMs"], t["overheadMs"], t["serializationTaxMs"], t["deadHopMs"]) == (1120, 180, 220, 220)
    assert "prefixReuseRatio" not in t
    enriched = [dict(a, prefix_hit_tokens=1, prompt_tokens=2) for a in attempts]
    t2 = ou.build_loop_trace(enriched, wall_ms=1300, exit="converged", max_budget=4)
    assert (t2["modelMs"], t2["overheadMs"], t2["serializationTaxMs"], t2["deadHopMs"]) == (1120, 180, 220, 220)
    assert ou.selfcheck()["arithmetic_ok"] is True
