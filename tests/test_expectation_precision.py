# SPDX-License-Identifier: Apache-2.0
"""Independent decimal checks on the derived expectation. No inference or timing."""
from decimal import Decimal, localcontext
import math
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "torch-ext"))
import szl_ouroboros as ou  # noqa: E402


def reference(a, k):
    with localcontext() as c:
        c.prec = 90
        c.Emin = -9999999999
        x = Decimal.from_float(a)
        if x == 1:
            return float(k + 1)
        return float((1 - x ** (k + 1)) / (1 - x))


@pytest.mark.parametrize("alpha", [
    0.0, math.ulp(0.0), 1e-15, 0.01, 0.25, 0.5, 0.625,
    0.9, 0.999, 0.999999, 0.999999999, 1 - 2**-52, math.nextafter(1.0, 0.0), 1.0,
])
@pytest.mark.parametrize("k", [0, 1, 3, 7, 32, 127, 10_000, 1_000_000, 10_000_000])
def test_matches_independent_decimal_reference(alpha, k):
    expected = reference(alpha, k)
    result = ou.expected_tokens_per_step(alpha, k)
    assert 1.0 <= result <= float(k + 1)
    assert abs(result - expected) <= 4 * math.ulp(expected)


def test_legal_attempt_with_nearly_perfect_acceptance():
    result = ou.prefix_spec_accounting(
        [{"draft_accepted": 999_999_999, "draft_proposed": 1_000_000_000}], draft_length=7,
    )
    expected = reference(999_999_999 / 1_000_000_000, 7)
    assert abs(result["expectedTokensPerStep"] - expected) <= 4 * math.ulp(expected)
    assert result["labels"]["expectedTokensPerStep"] == "DERIVED"


def test_very_large_draft_with_finite_sum():
    assert ou.expected_tokens_per_step(0.5, 10**500) == 2.0


def test_unrepresentable_result_rejected():
    with pytest.raises(ValueError, match="finite"):
        ou.expected_tokens_per_step(1.0, 10**500)
