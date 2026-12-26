# proofgate Demo Evidence: Email Validation Gate (3-Stage Pipeline)

- **Timestamp (UTC):** `2026-12-26T10:10:22Z`
- **Provider:** `mlx`
- **Model:** `mlx-community/DeepSeek-Prover-V2-7B-4bit`
- **Model load time:** `2.78 s`
- **Overall demo check:** `PASS (expected good=PASS and bad=FAIL)`

| File | Stage 1: Contract | Stage 2: Prover LLM | Stage 3: Lean 4 Spec | Gate Status |
| --- | --- | --- | --- | --- |
| `demo/good_email_validator.py` | 12/12 | 26.18 tok/s | `PASSED` (kernel) | **PASS** |
| `demo/bad_email_validator.py` | 3/12 | 26.5 tok/s | `FAILED` (static) | **FAIL** |

## `demo/good_email_validator.py` — **PASS**

### Stage 1: Failing Contract Cases
- None — all 12 edge cases passed.

### Stage 2: Prover LLM Output (`26.18 tok/s`, `12.26 s`)

````text
### 1. GATE VERDICT: PASS

### 2. One-sentence reason referencing the email invariant(s)
The `is_valid_email` function correctly implements the email validation rules specified in the problem statement. The function enforces the following invariants:
1. The email must be a non-empty string.
2. The email must contain exactly one `@` symbol.
3. The local part and domain part of the email must be non-empty.
4. The local part and domain part of the email must not start or end with a dot (.).
5. The domain part must not contain two consecutive dots (..).
6. The domain part must not contain any invalid characters like `-` at the start or end of a label.
7. The domain part must have at least two labels (i.e., at least two `.`s).
8. The entire email must match the regular expression `^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$`.

### 3. A short Lean 4 theorem signature stating the exact email invariant that holds or fails.
The Lean 4 theorem signature for the `is_valid_email` function is:
```lean4
theorem is_valid_email_correct (email : String) : is_valid_email email ↔ _
```

### Explanation:
- The
````

### Stage 3: Lean 4 Spec Verification — `PASSED`
- **Spec file:** `demo/lean/good_email_spec.lean`
- **Kernel checked:** `True`
- **Compile time:** `1.35 s`

#### LLM-Generated Lean 4 Block Check — `FAILED`
- `good_email_validator.py:llm#block-1`: `FAILED` — lean exited with code 1

## `demo/bad_email_validator.py` — **FAIL**

### Stage 1: Failing Contract Cases
- `'@'` → expected `False`, got `True`
- `'alice@'` → expected `False`, got `True`
- `'@example.com'` → expected `False`, got `True`
- `'alice@localhost'` → expected `False`, got `True`
- `'alice@example..com'` → expected `False`, got `True`
- `'alice@.example.com'` → expected `False`, got `True`
- `'alice smith@example.com'` → expected `False`, got `True`
- `'a@b@c.com'` → expected `False`, got `True`
- `'alice@example.c'` → expected `False`, got `True`

### Stage 2: Prover LLM Output (`26.5 tok/s`, `9.28 s`)

````text
### 1. GATE VERDICT: FAIL

### 2. One-sentence reason referencing the email invariant(s)
The `is_valid_email` function incorrectly implements an email validator. It only checks for the presence of the `@` symbol, which is a necessary but not sufficient condition for a valid email address. The function fails to validate the domain, TLD, and other required components of a valid email address.

### 3. A short Lean 4 theorem signature stating the exact email invariant that holds or fails.
The Lean 4 theorem signature for the email invariant that holds or fails is:

```lean4
theorem bad_email_validator_fails (email : String) : 
    is_valid_email email ↔ "@" ∈ email := by
  sorry
```

This theorem states that the `is_valid_email` function correctly implements the invariant that an email is valid if and only if the `@` symbol is present in the string. The `is_valid_email` function does not correctly validate the domain, TLD, etc., as required for a valid email address.
````

### Stage 3: Lean 4 Spec Verification — `FAILED`
- **Spec file:** `demo/lean/bad_email_spec.lean`
- **Kernel checked:** `False`
- **Forbidden tokens:** `sorry`
- **Detail:** Rejected unverified/unsafe Lean token(s): sorry

#### LLM-Generated Lean 4 Block Check — `FAILED`
- `bad_email_validator.py:llm#block-1`: `FAILED` — Rejected unverified/unsafe Lean token(s): sorry
