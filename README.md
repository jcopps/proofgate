# proofgate

**Enterprise CI/CD gate for local LLM hardware-fit checks (`llmfit`) and ephemeral MLX smoke tests.**

`proofgate` helps engineering teams avoid out-of-memory crashes, unapproved model licenses, and slow runtimes before shipping local/on-prem LLM workloads — with **zero-install policy checks** on every PR and **isolated, self-cleaning Apple Silicon smoke tests** on demand.

```mermaid
flowchart LR
    A["Pull Request / Dispatch"] --> B["Tier 1: Fast Policy Gate (seconds)"]
    B --> C["llmfit hardware fit, RAM %, license, est. tok/s"]
    B --> D["Deterministic contract tests (pytest)"]
    C --> E{"Pass?"}
    D --> E
    E -- No --> F["Block PR (exit 1) + Job Summary"]
    E -- Yes --> G["Tier 2 (optional): Isolated MLX Smoke Test"]
    G --> H["Measure real load time & tok/s in runner.temp"]
    H --> I["Upload JSON report + cleanup (if: always)"]
```

---

## 5-Minute Quickstart

### Option A — Try the Email Validation Demo Instantly *(no GPU, no download)*

See how `proofgate` passes valid code (`exit 0`) and blocks buggy code (`exit 1`) in under a second:

```bash
git clone https://github.com/jcopps/proofgate.git
cd proofgate

# Runs both good (PASS 12/12) and bad (FAIL 3/12) examples
python3 demo/run_demo.py --all --contract-only
```

### Option B — Check Hardware Fit with `llmfit` *(no model weights downloaded)*

Install [`llmfit`](https://github.com/AlexsJones/llmfit) (or use the SHA-256 verified release binary from [`.github/workflows/llm-hardware-gate.yml`](.github/workflows/llm-hardware-gate.yml)), then run:

```bash
python3 scripts/check_llm_fit.py \
  --policy configs/policy.example.json \
  --report reports/llmfit-report.json
```

`scripts/check_llm_fit.py` is **100% Python stdlib** — you can copy that single file into any repo and run it without installing extra packages.

### Option C — Full Ephemeral MLX Smoke Test *(Apple Silicon, fully removable)*

Keeps the virtual environment, `uv` cache, **and** Hugging Face weights inside one removable directory (`.sandbox-prover-v2/`):

```bash
# 1. Create an isolated sandbox (nothing touches ~/.cache/huggingface)
export SANDBOX_DIR="$PWD/.sandbox-prover-v2"
mkdir -p "$SANDBOX_DIR/.hf_cache"
UV_CACHE_DIR="$SANDBOX_DIR/.uv_cache" uv venv "$SANDBOX_DIR/.venv"
UV_CACHE_DIR="$SANDBOX_DIR/.uv_cache" uv pip install --python "$SANDBOX_DIR/.venv/bin/python" mlx-lm

# 2. Run the policy gate + real MLX inference smoke test
"$SANDBOX_DIR/.venv/bin/python" scripts/check_llm_fit.py \
  --policy configs/policy.example.json \
  --smoke-test \
  --sandbox-dir "$SANDBOX_DIR"

# 3. Run the email validation demo with the cached model
"$SANDBOX_DIR/.venv/bin/python" demo/run_demo.py --all

# 4. Delete everything cleanly when you're done (reclaims ~4.3 GB)
bash cleanup.sh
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
  gate:
    uses: jcopps/proofgate/.github/workflows/llm-hardware-gate.yml@main
    with:
      policy_path: configs/policy.example.json
      run_smoke_test: false # set true for nightly/release on Apple Silicon runner
      model_id: mlx-community/DeepSeek-Prover-V2-7B-4bit
```

When running inside GitHub Actions, `check_llm_fit.py` automatically appends a Markdown PASS/FAIL summary table to **`$GITHUB_STEP_SUMMARY`** and uploads `reports/*.json` as artifacts.

> **Using Linux / non-Mac runners?** Run `scripts/check_llm_fit.py` on `ubuntu-latest` with a hardware profile passed to `llmfit` (e.g., `llmfit --profile ...`), or run `demo/run_demo.py --contract-only` in standard CI (see [`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

---

## Policy Configuration (`configs/policy.example.json`)

Validated against [`configs/policy.schema.json`](configs/policy.schema.json):

| Key | Purpose | Example |
| --- | --- | --- |
| `model` | Target Hugging Face MLX model ID for smoke testing | `"mlx-community/DeepSeek-Prover-V2-7B-4bit"` |
| `llmfit_model_query` | Model ID queried in `llmfit info` *(useful proxy when a specific quant repo is not indexed)* | `"deepseek-ai/DeepSeek-R1-0528-Qwen3-8B"` |
| `ram_cap_gb` | Memory ceiling in GB (`12` matches macOS Metal limit on 18 GB Macs) | `12` |
| `max_context` | Context token cap for memory estimation | `8192` |
| `min_fit_level` | Minimum fit (`too_tight`, `marginal`, `good`, `perfect`) | `"good"` |
| `max_memory_utilization_pct` | Upper bound on memory usage percentage | `85.0` |
| `min_estimated_tps` | Minimum baseline tok/s from `llmfit` | `10.0` |
| `allowed_licenses` | Case-insensitive license allowlist | `["mit", "apache-2.0"]` |
| `smoke_test` | `enabled`, `prompt`, `max_tokens`, `min_measured_tps` | `{ "min_measured_tps": 10.0 }` |

> **Why does `configs/policy.example.json` set `llmfit_model_query`?** At the time of writing, `llmfit` indexes `DeepSeek-Prover-V2-671B` only (not the 7B variant), so the example uses `deepseek-ai/DeepSeek-R1-0528-Qwen3-8B` as a conservative 8B hardware-fit proxy while the MLX smoke test runs the actual `DeepSeek-Prover-V2-7B-4bit` model.

---

## Real Demo Evidence (Apple M3 Pro, 18 GB)

Full unedited run captured in [`demo/evidence/EVIDENCE.md`](demo/evidence/EVIDENCE.md) and [`demo/evidence/email-validation-evidence.json`](demo/evidence/email-validation-evidence.json) *(cached load time: **1.89 s**)*:

| File | Contract Tests | Gate Status | Model Verdict | Speed |
| --- | --- | --- | --- | --- |
| [`demo/good_email_validator.py`](demo/good_email_validator.py) | `12/12` | **PASS** *(exit `0`)* | `PASS` | `25.97 tok/s` |
| [`demo/bad_email_validator.py`](demo/bad_email_validator.py) | `3/12` | **FAIL** *(exit `1`)* | `FAIL` | `26.7 tok/s` |

See [`demo/README.md`](demo/README.md) for why deterministic tests drive the hard CI exit code while LLM output is treated as advisory diagnostics / Lean 4 spec sketches.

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
│       └── llm-hardware-gate.yml       # Reusable workflow_call + Apple Silicon MLX smoke test
├── configs/
│   ├── policy.example.json
│   └── policy.schema.json
├── demo/
│   ├── README.md
│   ├── good_email_validator.py
│   ├── bad_email_validator.py
│   ├── run_demo.py
│   └── evidence/
│       ├── EVIDENCE.md
│       └── email-validation-evidence.json
├── scripts/
│   └── check_llm_fit.py                # Stdlib-only CI policy gate + optional MLX smoke test
├── tests/
│   ├── test_check_llm_fit.py
│   └── test_demo_validators.py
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
