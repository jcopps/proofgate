"""Auto-generated regression tests produced by proofgate verify_pr.py."""

import importlib.util
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_fn(rel_path: str, func_name: str):
    spec = importlib.util.spec_from_file_location("target_mod", ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, func_name)

def test_calculate_checkout_total_1_case_name():
    fn = _load_fn("demo/pr_examples/pricing_bug.py", "calculate_checkout_total")
    result = fn(*[], **{'subtotal': 100, 'discount_pct': 150})
    assert (result >= 0), f'got {result!r}'

def test_calculate_checkout_total_2_case_name():
    fn = _load_fn("demo/pr_examples/pricing_bug.py", "calculate_checkout_total")
    result = fn(*[], **{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 1000})
    assert (result >= 0), f'got {result!r}'

def test_calculate_checkout_total_3_case_name():
    fn = _load_fn("demo/pr_examples/pricing_bug.py", "calculate_checkout_total")
    result = fn(*[], **{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 10000})
    assert (result >= 0), f'got {result!r}'

def test_calculate_checkout_total_4_case_name():
    fn = _load_fn("demo/pr_examples/pricing_bug.py", "calculate_checkout_total")
    result = fn(*[], **{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 100000})
    assert (result >= 0), f'got {result!r}'

def test_calculate_checkout_total_5_case_name():
    fn = _load_fn("demo/pr_examples/pricing_bug.py", "calculate_checkout_total")
    result = fn(*[], **{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 1000000})
    assert (result >= 0), f'got {result!r}'
