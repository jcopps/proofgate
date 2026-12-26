"""Fixed checkout pricing function that enforces bounds and non-negative totals."""

from __future__ import annotations


def calculate_checkout_total(
    subtotal: float,
    discount_pct: float = 0.0,
    coupon_amount: float = 0.0,
    tax_rate: float = 0.0,
) -> float:
    """Compute final checkout total with strict invariant validation."""
    if subtotal < 0:
        raise ValueError("subtotal must be non-negative")
    if not (0.0 <= discount_pct <= 100.0):
        raise ValueError("discount_pct must be between 0 and 100")
    if coupon_amount < 0:
        raise ValueError("coupon_amount must be non-negative")
    if tax_rate < 0:
        raise ValueError("tax_rate must be non-negative")
    discounted = max(0.0, subtotal * (1.0 - discount_pct / 100.0) - coupon_amount)
    return round(discounted * (1.0 + tax_rate), 2)
