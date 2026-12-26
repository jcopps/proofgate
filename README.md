# proofgate

[![CI](https://github.com/jcopps/proofgate/actions/workflows/ci.yml/badge.svg)](https://github.com/jcopps/proofgate/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/tag/jcopps/proofgate?label=release)](https://github.com/jcopps/proofgate/releases/tag/v0.1.0)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Gate software releases with mathematical verification using open-source LLMs.**

`proofgate` helps engineering teams gate pull requests and software releases using **deterministic invariant checks** and **open-source prover LLMs** (defaulting to `DeepSeek-Prover-V2-7B-4bit`) that diagnose failing edge cases and draft Lean 4 theorem specifications.

- **Today (3-stage gate):**
  1. **Stage 1 — Deterministic contract tests & property-based fuzzing:** Enforces concrete edge-case invariants directly against real code (`pytest` / `hypothesis` for Python, `node --test` for JS/TS, `go test` for Go).
  2. **Stage 2 — Open-source prover LLM (`DeepSeek-Prover-V2-7B-4bit` by default):** Diagnoses violated invariants on any file or PR diff and drafts Lean 4 theorem specs + fuzz tests via swappable backends (**`mlx`**, **`ollama`**, or any **OpenAI-compatible** endpoint).
  3. **Stage 3 — Lean 4 verification + closed-loop proof repair (`scripts/verify_lean.py`):** Rejects unverified/unsafe proof holes (`sorry`, `admit`, `native_decide`, `axiom`, `unsafe`, `implemented_by`, `@[extern]`), runs the real **`lean` kernel compiler** whenever Lean 4 is installed, and optionally feeds compiler errors back into the prover LLM (`--repair-retries 1..3`) until the proof compiles cleanly.
- **How it runs:** Pre-flight hardware/license gating uses [`llmfit`](https://github.com/AlexsJones/llmfit) so models fit your CI runners before weights are downloaded.

```mermaid
flowchart LR
    A["Pull Request / Release"] --> B["Stage 1: Contract Tests (pytest)"]
    A --> C["Pre-flight Policy (llmfit: RAM, license, est. tok/s)"]
    B --> D["Stage 2: Open-Source Prover LLM"]
    C --> D
    D --> E["Stage 3: Lean 4 Verifier (verify_lean.py)"]
    E --> F{"sorry / compiler error / failed test?"}
    F -- Yes --> G["Block Release (exit 1) + Job Summary"]
    F -- No --> H["Approve + Upload Evidence Artifact"]
```

---

## Stages of Proof (0 → 5)

`proofgate` never trusts an LLM to approve code on its own. Every stage adds an independent layer of assurance:

```mermaid
flowchart LR
    S0["Stage 0: Pre-Flight Policy\n(check_llm_fit.py)"] --> S1["Stage 1: Scope & Risk\n(AST / Diff Analysis)"]
    S1 --> S2["Stage 2: Scenario & Spec Discovery\n(Open-Source Prover LLM)"]
    S2 --> S3["Stage 3: Executable Proof\n(Contracts, Subprocess Probes & Fuzzing)"]
    S3 --> S4["Stage 4: Formal Proof\n(Lean 4 Proof-Hole Scan + Kernel)"]
    S4 --> S5["Stage 5: Standard Reports\n(SARIF, JUnit XML, JSON, MD, pytest)"]
```

| Stage | What It Proves / Checks | Script / Entry Point | Hard Gate (`exit 1`)? |
| --- | --- | --- | --- |
| **Stage 0 — Pre-Flight Hardware & License Policy** | Chosen model fits CI hardware (RAM %, context cap, est. tok/s) and matches `allowed_licenses` *before* downloading weights. | [`scripts/check_llm_fit.py`](scripts/check_llm_fit.py) (`llmfit`) | **Yes** (policy breach or disallowed license) |
| **Stage 1 — Diff Scope & Risk Ranking** | Finds added/modified functions from a PR diff (`--git-diff` / `--diff` / `--file`), detects languages, and ranks by complexity/risk. | [`scripts/verify_pr.py`](scripts/verify_pr.py) · [`scripts/verify_target.py`](scripts/verify_target.py) | N/A *(selects verification scope)* |
| **Stage 2 — Scenario, Invariant & Spec Discovery** | Uses a swappable LLM (`mlx` default, `ollama`, `openai_compat`) to propose edge-case probes, invariants, fuzz tests, and Lean 4 specs. | [`scripts/verify_pr.py`](scripts/verify_pr.py) · [`scripts/verify_target.py`](scripts/verify_target.py) | **Yes** in `verify_pr.py` if 0 executable probes are produced *(no silent `PASS`)* |
| **Stage 3 — Executable Verification (Real Code)** | Runs contract tests, AST-validated probes in an isolated `python -I` subprocess with timeout, and optional fuzzing (`hypothesis`, `node --test`, `go test`). | [`scripts/verify_pr.py`](scripts/verify_pr.py) · [`scripts/verify_target.py`](scripts/verify_target.py) · [`demo/run_demo.py`](demo/run_demo.py) | **Yes** *(counterexample, crash, or timeout)* |
| **Stage 4 — Formal Proof (Lean 4)** | Rejects proof holes/bypasses (`sorry`, `admit`, `native_decide`, `axiom`, `unsafe`, `implemented_by`, `@[extern]`), runs the Lean 4 kernel when installed, and supports closed-loop repair (`--repair-retries 1..3`). | [`scripts/verify_lean.py`](scripts/verify_lean.py) · [`scripts/verify_target.py`](scripts/verify_target.py) | **Yes** *(forbidden token, compiler error, or missing `lean` with `--require-lean`)* |
| **Stage 5 — Standard Reports & Regressions** | Emits **SARIF v2.1.0**, **JUnit XML**, JSON, Markdown (`$GITHUB_STEP_SUMMARY`), and a runnable **`pytest`** regression suite. | [`scripts/report_formats.py`](scripts/report_formats.py) | Artifact output |

---

## Standardized Reports (SARIF v2.1.0 & JUnit XML)

Like **Ruff**, **Semgrep**, **CodeQL**, and **SonarQube**, `proofgate` can emit industry-standard reports via [`scripts/report_formats.py`](scripts/report_formats.py) (stdlib-only):

```bash
python3 scripts/verify_pr.py \
  --git-diff origin/main...HEAD \
  --verify-lean \
  --sarif reports/proofgate.sarif \
  --junit-xml reports/proofgate-junit.xml \
  --emit-pytest reports/test_proofgate_generated.py
```

- **SARIF v2.1.0 (`--sarif`):** Works natively with **GitHub Code Scanning** (inline PR annotations + Security tab via `github/codeql-action/upload-sarif`), **SonarQube** external issue import, **VS Code SARIF Viewer**, and **DefectDojo**. Sample: [`demo/evidence/pr-pricing-bug.sarif`](demo/evidence/pr-pricing-bug.sarif).
- **JUnit XML (`--junit-xml`):** Works natively with **GitHub Actions**, **GitLab CI**, **Jenkins**, **Azure DevOps**, and **CircleCI** test tabs. Sample: [`demo/evidence/pr-pricing-bug.junit.xml`](demo/evidence/pr-pricing-bug.junit.xml).

### Rule ID Catalog (`PGxxx`)

| Rule ID | Name | Default Level | Meaning |
| --- | --- | --- | --- |
| `PG001` | `PolicyThresholdFailed` | `error` | `llmfit` RAM, fit level, or tok/s threshold breached |
| `PG002` | `LicenseNotAllowed` | `error` | Model license not in `allowed_licenses` |
| `PG010` | `InvariantViolation` | `error` | Executable probe violated its invariant (counterexample found) |
| `PG011` | `ProbeRuntimeFailure` | `error` | Unexpected exception, crash, or timeout during probe |
| `PG012` | `NoExecutableProbes` | `warning` | Model produced no executable probes (refused silent `PASS`) |
| `PG020` | `LeanForbiddenToken` | `error` | Lean 4 spec/proof contains `sorry`, `admit`, `native_decide`, `axiom`, `unsafe`, etc. |
| `PG021` | `LeanKernelError` | `error` | Lean 4 compiler/kernel rejected the theorem or proof |
| `PG030` | `ContractTestFailed` | `error` | Deterministic contract edge-case test failed |

---

## End-to-End Verification on *Any* PR (`scripts/verify_pr.py`)

No hand-written per-file tests required. Point `verify_pr.py` at **any git diff or Python file** (simple or complex):

```bash
# Verify a git PR diff (automatically finds and risk-ranks changed functions)
python3 scripts/verify_pr.py --git-diff origin/main...HEAD --verify-lean

# Or verify a single file with the local MLX prover model
.sandbox-prover-v2/.venv/bin/python scripts/verify_pr.py \
  --file demo/pr_examples/pricing_bug.py \
  --verify-lean

# Or swap providers (Ollama / OpenAI-compatible gateway)
OPENAI_API_KEY="sk-..." python3 scripts/verify_pr.py \
  --git-diff origin/main...HEAD \
  --provider openai_compat --model gpt-4o-mini
```

**What it does automatically:**
1. Parses the diff with Python `ast` and ranks changed functions by risk (branches, loops, exceptions, sensitive domains like auth/pricing/SQL/parsing).
2. Prompts the open-source prover LLM to propose **adversarial edge-case probes** + boolean invariants (with fallback parsing if a reasoning model emits markdown instead of JSON, and **zero silent PASS** if 0 probes parse).
3. Safety-checks every expression via AST allowlist (blocks `import`, `eval`, `exec`, `open`, `os`/`sys`/`subprocess`, dunders) and runs each probe in an **isolated subprocess** with a timeout against the **real** code.
4. Optionally runs `scripts/verify_lean.py` on any generated Lean 4 theorem blocks.
5. Writes a PR-ready Markdown report (`reports/pr-verification.md` + `$GITHUB_STEP_SUMMARY`), JSON evidence, and a **runnable `pytest` regression suite** (`reports/test_proofgate_generated.py`).

### Real Counterexample Discovery on `demo/pr_examples/pricing_bug.py`

With **zero hand-written tests**, `mlx-community/DeepSeek-Prover-V2-7B-4bit` analyzed [`pricing_bug.py`](demo/pr_examples/pricing_bug.py), executed 5 probes in isolated subprocesses, **blocked the run (`exit 1`)**, and emitted [`demo/evidence/test_pricing_bug_generated.py`](demo/evidence/test_pricing_bug_generated.py):

| Probe Input | Invariant | Actual Result | Gate |
| --- | --- | --- | --- |
| `subtotal=100, discount_pct=150` | `result >= 0` | **`-50.0`** | **FAIL** |
| `subtotal=100, discount_pct=0, coupon_amount=1000` | `result >= 0` | **`-900.0`** | **FAIL** |
| `subtotal=100, discount_pct=0, coupon_amount=10000` | `result >= 0` | **`-9900.0`** | **FAIL** |
| `subtotal=100, discount_pct=0, coupon_amount=100000` | `result >= 0` | **`-99900.0`** | **FAIL** |
| `subtotal=100, discount_pct=0, coupon_amount=1000000` | `result >= 0` | **`-999900.0`** | **FAIL** |

Full unedited output: [`demo/evidence/PR_VERIFICATION_DEMO.md`](demo/evidence/PR_VERIFICATION_DEMO.md).

---

## Sample Output

### Real Demo Run — 3-Stage Email Validation Gate (Apple M3 Pro, 18 GB)

Captured live from [`demo/evidence/EVIDENCE.md`](demo/evidence/EVIDENCE.md) using `mlx-community/DeepSeek-Prover-V2-7B-4bit` *(cached load time: **2.78 s**)* and **Lean `4.37.1`**:

| File | Stage 1: Contract | Stage 2: Prover LLM | Stage 3: Lean 4 Spec | Gate Status |
| --- | --- | --- | --- | --- |
| [`demo/good_email_validator.py`](demo/good_email_validator.py) | `12/12` | `26.18 tok/s` | `PASSED` *(kernel, `1.35 s`)* | **PASS** *(exit `0`)* |
| [`demo/bad_email_validator.py`](demo/bad_email_validator.py) | `3/12` | `26.5 tok/s` | `FAILED` *(rejected `sorry`)* | **FAIL** *(exit `1`)* |

#### Input-by-Input Demo Results

Every input below is tested against both Python validators and kernel-checked in [`demo/lean/good_email_spec.lean`](demo/lean/good_email_spec.lean) (Lean `4.37.1`, zero `sorry`):

| Input | Expected | `good_email_validator.py` | `bad_email_validator.py` | Lean 4 Theorem (`good_email_spec.lean`) |
| --- | --- | --- | --- | --- |
| `'alice@example.com'` | `True` | `True` (PASS) | `True` (PASS) | `valid_simple` |
| `'alice.smith+tag@sub.example.org'` | `True` | `True` (PASS) | `True` (PASS) | `valid_subaddress` |
| `''` | `False` | `False` (PASS) | `False` (PASS) | `rejects_empty` |
| `'@'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_bare_at` |
| `'alice@'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_missing_domain` |
| `'@example.com'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_missing_local` |
| `'alice@localhost'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_no_tld_dot` |
| `'alice@example..com'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_double_dot` |
| `'alice@.example.com'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_leading_domain_dot` |
| `'alice smith@example.com'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_whitespace` |
| `'a@b@c.com'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_multiple_at` |
| `'alice@example.c'` | `False` | `False` (PASS) | `True` (FAIL) | `rejects_short_tld` |

*(Plus two universal theorems proved in Lean 4 for all character lists: `requires_single_at` and `rejects_any_whitespace`.)*

```text
$ .sandbox-prover-v2/.venv/bin/python demo/run_demo.py --all --require-lean
Provider: mlx | Model: mlx-community/DeepSeek-Prover-V2-7B-4bit (load 2.78s)
  [PASS] demo/good_email_validator.py (12/12 tests, 26.18 tok/s, lean=passed)
  [FAIL] demo/bad_email_validator.py (3/12 tests, 26.5 tok/s, lean=failed)
Evidence written to:
  - demo/evidence/email-validation-evidence.json
  - demo/evidence/EVIDENCE.md
```

<details>
<summary><strong>Expand real model output for the failing case (<code>bad_email_validator.py</code>)</strong></summary>

Failing edge cases caught by the contract gate: `'@'`, `'alice@'`, `'@example.com'`, `'alice@localhost'`, `'alice@example..com'`, `'alice@.example.com'`, `'alice smith@example.com'`, `'a@b@c.com'`, `'alice@example.c'`.

````text
### 1. GATE VERDICT: FAIL

### 2. One-sentence reason referencing the email invariant(s)
The `is_valid_email` function incorrectly implements an email validator. It only checks for the presence of the `@` symbol, which is a necessary but not sufficient condition for a valid email address. The function fails to validate the domain, TLD, and other required components of a valid email address.

### 3. A short Lean 4 theorem signature stating the exact email invariant that holds or fails.
```lean4
theorem bad_email_validator_fails (email : String) : 
    is_valid_email email ↔ "@" ∈ email := by
  sorry
```
````

</details>

<details>
<summary><strong>Expand GitHub Actions <code>$GITHUB_STEP_SUMMARY</code> preview</strong></summary>

```markdown
## proofgate Result: **PASS**

- **Provider:** `mlx`
- **Target model:** `mlx-community/DeepSeek-Prover-V2-7B-4bit`
- **Policy:** `configs/policy.example.json`

### llmfit Policy Gate: `PASSED`

| Check | Actual | Threshold | Result |
| --- | --- | --- | --- |
| `min_fit_level` | `good` | `good` | **PASS** |
| `max_memory_utilization_pct` | `81.8` | `85.0` | **PASS** |
| `min_estimated_tps` | `10.1` | `10.0` | **PASS** |
| `allowed_licenses` | `mit` | `['mit', 'apache-2.0']` | **PASS** |
```

</details>

---

## 5-Minute Quickstart

> **Quick note:** Only **Option C** (or switching to `ollama` / `openai_compat`) invokes a live LLM. **Options A & B** intentionally skip model downloads so they run in seconds on every PR and Linux CI runner.

### Option A — Try the Email Validation Gate Instantly *(no GPU, no download)*

```bash
git clone https://github.com/jcopps/proofgate.git
cd proofgate

# Runs both good (PASS 12/12) and bad (FAIL 3/12) contract tests
python3 demo/run_demo.py --all --contract-only
```

### Option B — Check Hardware Fit with `llmfit` *(no model weights downloaded)*

Install [`llmfit`](https://github.com/AlexsJones/llmfit) (or use the SHA-256 verified release binary from [`.github/workflows/llm-hardware-gate.yml`](.github/workflows/llm-hardware-gate.yml)), then run:

```bash
python3 scripts/check_llm_fit.py \
  --policy configs/policy.example.json \
  --report reports/llmfit-report.json
```

`scripts/check_llm_fit.py` is **100% Python stdlib** — copy that single file into any repo and run it with zero extra packages.

### Option C — One-Command Isolated Sandbox *(default MLX provider + optional Lean 4 & Hypothesis)*

Keeps the virtual environment, `uv` cache, Hugging Face weights, **and** optional Lean 4 toolchain inside one removable directory (`.sandbox-prover-v2/`):

```bash
# 1. Bootstrap isolated sandbox (add --with-lean and/or --with-hypothesis as needed;
#    use --no-mlx on Linux or API-only machines)
bash scripts/setup_sandbox.sh --with-lean --with-hypothesis

# 2. Run the policy gate + real MLX inference smoke test
.sandbox-prover-v2/.venv/bin/python scripts/check_llm_fit.py \
  --policy configs/policy.example.json \
  --smoke-test \
  --sandbox-dir .sandbox-prover-v2

# 3. Run the email validation demo (auto-detects .sandbox-prover-v2/.lean4/)
.sandbox-prover-v2/.venv/bin/python demo/run_demo.py --all --repair-retries 2

# 4. Delete everything cleanly when you're done (reclaims ~4.3+ GB)
bash cleanup.sh
```

### Option D — PR Diff / Generic-Target Mode *(any Python, JS/TS, or Go file or diff)*

Analyze any source file or pull request diff, propose edge-case invariants + property-based fuzz tests + a Lean 4 spec, and run closed-loop proof repair:

```bash
# Preview prompt + verify a companion Lean 4 spec (no LLM required)
python3 scripts/verify_target.py \
  --file demo/good_email_validator.py \
  --spec demo/lean/good_email_spec.lean \
  --prompt-only

# Gate a git diff with a live prover LLM + up to 3 Lean 4 repair retries
.sandbox-prover-v2/.venv/bin/python scripts/verify_target.py \
  --git-diff origin/main...HEAD \
  --repair-retries 3 \
  --report reports/target-report.json \
  --markdown-report reports/target-report.md

# Run a trusted property-based fuzz test file alongside verification
python3 scripts/verify_target.py \
  --file path/to/module.py \
  --fuzz-file tests/test_properties.py \
  --run-fuzz \
  --prompt-only
```

> **Security note:** `verify_target.py` only executes trusted user-supplied `--fuzz-file` suites when `--run-fuzz` is passed. LLM-generated Python Hypothesis tests are **never** executed automatically unless you explicitly opt in with `--execute-generated-fuzz`.

### Closed-Loop Proof Repair (`scripts/verify_lean.py`)

Feed static bypass rejections (`sorry`, `admit`, `native_decide`, `axiom`, `unsafe`) and exact `lean` compiler diagnostics back into the prover LLM until the proof compiles cleanly or retries are exhausted:

```bash
python3 scripts/verify_lean.py \
  --file path/to/spec.lean \
  --repair-retries 3 \
  --provider ollama \
  --model qwen2.5-coder:7b \
  --report reports/lean-repair-report.json
```

---

## Switching Providers & Models

Defaults in code are **`provider="mlx"`** and **`model="mlx-community/DeepSeek-Prover-V2-7B-4bit"`**.

**Precedence (highest → lowest):**
1. **CLI flags:** `--provider`, `--model`, `--base-url`, `--api-key-env`
2. **Environment variables:** `PROOFGATE_PROVIDER`, `PROOFGATE_MODEL`, `PROOFGATE_BASE_URL`, `PROOFGATE_API_KEY_ENV`
3. **Policy JSON:** `provider`, `model`, `smoke_test.base_url`, `smoke_test.api_key_env`
4. **Code defaults:** `mlx` / `mlx-community/DeepSeek-Prover-V2-7B-4bit`

| Provider | What It Connects To | Example Command |
| --- | --- | --- |
| **`mlx`** *(default)* | Local Apple Silicon (`mlx-lm`) | `python3 demo/run_demo.py --all` |
| **`ollama`** | Local/remote Ollama (`OLLAMA_HOST`, default `http://127.0.0.1:11434`) | `python3 scripts/check_llm_fit.py --skip-llmfit --smoke-test --provider ollama --model qwen2.5-coder:7b` |
| **`openai_compat`** | Any OpenAI-compatible API (OpenAI, vLLM, LM Studio, `llama-server`, Groq, Together, enterprise gateway) | `OPENAI_API_KEY=... python3 scripts/check_llm_fit.py --skip-llmfit --smoke-test --provider openai_compat --model gpt-4o-mini --base-url https://api.openai.com/v1` |

*(For local `openai_compat` servers on `localhost` / `127.0.0.1` such as LM Studio or `llama-server`, no API key is required.)*

You can also pass inputs via environment variables:

```bash
export PROOFGATE_PROVIDER=ollama
export PROOFGATE_MODEL=deepseek-r1:8b
python3 demo/run_demo.py --all
```

### Sample Commands for Other Models

Check hardware fit first for any local model:

```bash
llmfit --ram 12G info "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B"
```

**MLX (Apple Silicon — local isolated sandbox):**

```bash
# Default: formal theorem proving / Lean 4 diagnostics (3.62 GiB)
.sandbox-prover-v2/.venv/bin/python demo/run_demo.py --all \
  --provider mlx \
  --model mlx-community/DeepSeek-Prover-V2-7B-4bit

# Fast reasoning / low-RAM laptops (~5.6 GB)
.sandbox-prover-v2/.venv/bin/python scripts/check_llm_fit.py \
  --skip-llmfit --smoke-test \
  --provider mlx \
  --model microsoft/Phi-4-mini-flash-reasoning

# Coding-focused 7B (4-bit MLX)
.sandbox-prover-v2/.venv/bin/python demo/run_demo.py --all \
  --provider mlx \
  --model lmstudio-community/Qwen2.5-Coder-7B-Instruct-MLX-4bit

# Lightweight general model (~2.5 GB at 8-bit)
.sandbox-prover-v2/.venv/bin/python demo/run_demo.py --all \
  --provider mlx \
  --model Qwen/Qwen2.5-1.5B-Instruct

# Moonshot AI text MoE (16B total / ~3B active, ~9.5 GB at 4-bit)
.sandbox-prover-v2/.venv/bin/python scripts/check_llm_fit.py \
  --skip-llmfit --smoke-test \
  --provider mlx \
  --model mlx-community/Moonlight-16B-A3B-Instruct-4-bit
```

**Ollama (local or remote server):**

```bash
# Coding model
python3 demo/run_demo.py --all --provider ollama --model qwen2.5-coder:7b

# Reasoning model
python3 demo/run_demo.py --all --provider ollama --model deepseek-r1:8b

# Lightweight / fast CI smoke test
python3 scripts/check_llm_fit.py --skip-llmfit --smoke-test \
  --provider ollama --model llama3.2:3b

# Remote Ollama host
python3 scripts/check_llm_fit.py --skip-llmfit --smoke-test \
  --provider ollama --model qwen2.5-coder:7b \
  --base-url http://ollama.internal:11434
```

**OpenAI-compatible servers & gateways (`openai_compat`):**

```bash
# OpenAI API
OPENAI_API_KEY="sk-..." python3 demo/run_demo.py --all \
  --provider openai_compat \
  --model gpt-4o-mini \
  --base-url https://api.openai.com/v1

# Local LM Studio server (no API key required on localhost)
python3 demo/run_demo.py --all \
  --provider openai_compat \
  --model qwen2.5-coder-7b-instruct \
  --base-url http://127.0.0.1:1234/v1

# Local llama.cpp `llama-server` (no API key required on localhost)
python3 scripts/check_llm_fit.py --skip-llmfit --smoke-test \
  --provider openai_compat \
  --model local-model \
  --base-url http://127.0.0.1:8080/v1

# Self-hosted vLLM / enterprise gateway with a custom secret env var
VLLM_API_KEY="..." python3 scripts/check_llm_fit.py --skip-llmfit --smoke-test \
  --provider openai_compat \
  --model deepseek-ai/DeepSeek-R1-0528-Qwen3-8B \
  --base-url https://vllm.internal/v1 \
  --api-key-env VLLM_API_KEY
```

---

## Use `proofgate` in Your Own Repository

Call the reusable workflow directly from any repository's `.github/workflows/`:

```yaml
name: Model Gate

on:
  pull_request:
    paths: ["configs/**"]
  workflow_dispatch:

jobs:
  # Default: MLX on Apple Silicon runner (+ optional cached Lean 4 kernel checking)
  gate-mlx:
    uses: jcopps/proofgate/.github/workflows/llm-hardware-gate.yml@v0.1.0
    with:
      policy_path: configs/policy.example.json
      run_smoke_test: false # set true for nightly/release smoke tests
      run_kernel_lean: true # installs cached Lean 4 via elan and passes --require-lean
      lean_version: v4.37.1
      lean_spec_path: demo/lean/good_email_spec.lean # optional
      provider: mlx
      model_id: mlx-community/DeepSeek-Prover-V2-7B-4bit

  # Or override provider/model/endpoint (e.g. vLLM / OpenAI-compatible gateway)
  gate-api:
    uses: jcopps/proofgate/.github/workflows/llm-hardware-gate.yml@v0.1.0
    with:
      run_smoke_test: true
      provider: openai_compat
      model_id: gpt-4o-mini
      base_url: https://api.openai.com/v1
    secrets:
      OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

In GitHub Actions, `check_llm_fit.py` automatically appends the Markdown PASS/FAIL summary table to **`$GITHUB_STEP_SUMMARY`** and uploads `reports/*.json` as artifacts.

> **Using Linux / non-Mac runners?** Run `scripts/check_llm_fit.py` on `ubuntu-latest` with an `llmfit` hardware profile or HTTP provider (`ollama` / `openai_compat`), or run `demo/run_demo.py --contract-only` in standard CI (see [`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

---

## Policy Configuration (`configs/policy.example.json`)

Validated against [`configs/policy.schema.json`](configs/policy.schema.json):

| Key | Purpose | Example |
| --- | --- | --- |
| `provider` | Inference provider (`mlx`, `ollama`, `openai_compat`) | `"mlx"` |
| `model` | Target model ID (HF MLX repo, Ollama tag, or API model name) | `"mlx-community/DeepSeek-Prover-V2-7B-4bit"` |
| `llmfit_model_query` | Model ID queried in `llmfit info` *(useful proxy when a specific quant repo is not indexed)* | `"deepseek-ai/DeepSeek-R1-0528-Qwen3-8B"` |
| `ram_cap_gb` | Memory ceiling in GB (`12` matches macOS Metal limit on 18 GB Macs) | `12` |
| `max_context` | Context token cap for memory estimation | `8192` |
| `min_fit_level` | Minimum fit (`too_tight`, `marginal`, `good`, `perfect`) | `"good"` |
| `max_memory_utilization_pct` | Upper bound on memory usage percentage | `85.0` |
| `min_estimated_tps` | Minimum baseline tok/s from `llmfit` | `10.0` |
| `allowed_licenses` | Case-insensitive license allowlist | `["mit", "apache-2.0"]` |
| `smoke_test` | `enabled`, `prompt`, `max_tokens`, `min_measured_tps`, `base_url`, `api_key_env` | `{ "min_measured_tps": 10.0 }` |

> **Why does `configs/policy.example.json` set `llmfit_model_query`?** At the time of writing, `llmfit` indexes `DeepSeek-Prover-V2-671B` only (not the 7B variant), so the example uses `deepseek-ai/DeepSeek-R1-0528-Qwen3-8B` as a conservative 8B hardware-fit proxy while the smoke test runs the actual `DeepSeek-Prover-V2-7B-4bit` model.

---

## Troubleshooting

- **Hugging Face download hangs behind a corporate/local HTTP proxy:** Export `HF_HUB_DISABLE_XET=1` (already enabled by default inside `check_llm_fit.py`, `demo/run_demo.py`, and the workflow).
- **macOS 18 GB Mac shows less than 18 GB usable GPU memory:** Use `"ram_cap_gb": 12` (macOS caps Metal's GPU-available working set at ~12 GB on 18 GB unified memory machines).
- **`brew install llmfit` fails with SSL certificate errors behind a proxy:** Download the official SHA-256 verified release binary directly from GitHub, just as [`.github/workflows/llm-hardware-gate.yml`](.github/workflows/llm-hardware-gate.yml) does.
- **Reclaim disk space after testing locally:** Run `bash cleanup.sh` to delete `.sandbox-prover-v2/` (venv, `uv` cache, and model weights).

---

## Project Layout

```text
.
├── .github/
│   ├── dependabot.yml
│   └── workflows/
│       ├── ci.yml                      # Fast hosted ubuntu-latest tests + contract-only demo
│       └── llm-hardware-gate.yml       # Reusable workflow_call (mlx / ollama / openai_compat)
├── configs/
│   ├── policy.example.json
│   └── policy.schema.json
├── demo/
│   ├── README.md
│   ├── good_email_validator.py
│   ├── bad_email_validator.py
│   ├── lean/
│   │   ├── good_email_spec.lean        # Pure Lean 4 spec, zero sorry (kernel-checked)
│   │   └── bad_email_spec.lean         # Flawed spec with sorry (rejected by gate)
│   ├── run_demo.py                     # 3-stage runner (contracts + LLM + Lean 4)
│   └── evidence/
│       ├── EVIDENCE.md
│       └── email-validation-evidence.json
├── scripts/
│   ├── check_llm_fit.py                # Stdlib-only policy gate + swappable provider runner
│   ├── setup_sandbox.sh                # One-command isolated MLX + optional Lean 4 / Hypothesis setup
│   ├── verify_lean.py                  # Stdlib-only Lean 4 verifier + closed-loop proof repair
│   └── verify_target.py                # Generic file / PR diff mode + property-based fuzz runner
├── tests/
│   ├── test_check_llm_fit.py
│   ├── test_demo_validators.py
│   ├── test_verify_lean.py
│   └── test_verify_target.py
├── cleanup.sh
├── pyproject.toml
├── CONTRIBUTING.md
├── SECURITY.md
├── LICENSE
└── README.md
```

## Running Tests & Contributing

```bash
pytest
python3 demo/run_demo.py --all --contract-only
```

Contributions are welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md).

## License

[MIT](LICENSE)
