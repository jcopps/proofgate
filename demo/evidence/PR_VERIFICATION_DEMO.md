## proofgate PR Verification: **FAIL**

- **Provider / Model:** `mlx` / `mlx-community/DeepSeek-Prover-V2-7B-4bit`
- **Functions analyzed:** `1`
- **Probes executed:** `5` (`0` pass, **`5` fail**, `0` skipped)

| Function | File | Risk | Passed | Failed | Lean 4 | Status |
| --- | --- | --- | --- | --- | --- | --- |
| `calculate_checkout_total` | `demo/pr_examples/pricing_bug.py:6` | 10 | 0 | 5 | `skipped` | **FAIL** |

### Counterexamples found in `demo/pr_examples/pricing_bug.py` :: `calculate_checkout_total`
- **`case_name`** (`negative|boundary|stacking|empty|normal`): args=`[]`, kwargs=`{'subtotal': 100, 'discount_pct': 150}` — invariant violated: `result >= 0` failed for result=-50.0
- **`case_name`** (`negative|boundary|stacking|empty|normal`): args=`[]`, kwargs=`{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 1000}` — invariant violated: `result >= 0` failed for result=-900.0
- **`case_name`** (`negative|boundary|stacking|empty|normal`): args=`[]`, kwargs=`{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 10000}` — invariant violated: `result >= 0` failed for result=-9900.0
- **`case_name`** (`negative|boundary|stacking|empty|normal`): args=`[]`, kwargs=`{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 100000}` — invariant violated: `result >= 0` failed for result=-99900.0
- **`case_name`** (`negative|boundary|stacking|empty|normal`): args=`[]`, kwargs=`{'subtotal': 100, 'discount_pct': 0, 'coupon_amount': 1000000}` — invariant violated: `result >= 0` failed for result=-999900.0
