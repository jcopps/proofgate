"""Realistic checkout pricing example with subtle bugs for proofgate E2E PR verification."""

from __future__ import annotations


def calculate_checkout_total(
    subtotal: float,
    discount_pct: float = 0.0,
    coupon_amount: float = 0.0,
    tax_rate: float = 0.0,
) -> float:
    """Compute final checkout total after percentage discount, flat coupon, and tax.

    Buggy on purpose:
      1. Allows stacking discount_pct + coupon_amount below 0 (negative total / store owes buyer money!).
      2. Does not reject negative subtotal, discount_pct > 100, or negative tax_rate.
    """
    discounted = subtotal * (1.0 - discount_pct / 100.0) - coupon_amount
    return round(discounted * (1.0 + tax_rate), 2)
