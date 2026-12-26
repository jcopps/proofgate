# proofgate — Enterprise LLM Hardware-Fit & MLX CI/CD Gate

A lightweight, drop-in CI/CD gate for engineering teams deploying local/on-prem LLMs. It combines:

1. **Pre-flight policy checks via [`llmfit`](https://github.com/AlexsJones/llmfit)** — verifies fit level, memory utilization headroom, license allowlist, and baseline tok/s against a JSON policy before approving model or hardware changes.
2. **Optional ephemeral MLX smoke tests (`mlx-lm`)** — runs a real inference check on Apple Silicon (e.g., `mlx-community/DeepSeek-Prover-V2-7B-4bit`) inside a **single self-contained sandbox directory** (isolated venv, `uv` cache, and `HF_HOME` model cache) and deletes everything in an `if: always()` teardown step.

---

## Quick Start (Local, Fully Removable)

```bash
# 1. Create an isolated sandbox (keeps venv, uv cache, and HF weights contained)
export SANDBOX_DIR="$PWD/.sandbox-prover-v2"
mkdir -p "$SANDBOX_DIR/.hf_cache"
UV_CACHE_DIR="$SANDBOX_DIR/.uv_cache" uv venv "$SANDBOX_DIR/.venv"
UV_CACHE_DIR="$SANDBOX_DIR/.uv_cache" uv pip install --python "$SANDBOX_DIR/.venv/bin/python" mlx-lm

# 2. Run the policy gate + MLX smoke test
"$SANDBOX_DIR/.venv/bin/python" scripts/check_llm_fit.py \
  --policy configs/policy.example.json \
  --smoke-test \
  --sandbox-dir "$SANDBOX_DIR"

# 3. Remove everything completely
bash cleanup.sh
```

## CI/CD Integration

See [`.github/workflows/llm-hardware-gate.yml`](.github/workflows/llm-hardware-gate.yml):

- **On pull requests:** Runs the fast `llmfit` policy gate (no large model download) and uploads `reports/*.json`.
- **On manual dispatch (`run_smoke_test: true`):** Installs `mlx-lm` in `${{ runner.temp }}/llm-gate-sandbox`, downloads the model into that temp `HF_HOME`, measures load time and tokens/sec, enforces `min_measured_tps`, and deletes the entire sandbox in `if: always()`.

## Policy Schema (`configs/policy.example.json`)

| Key | Purpose |
| --- | --- |
| `model` | Target Hugging Face MLX model ID for smoke testing |
| `llmfit_model_query` | Model ID to evaluate in `llmfit info` (fallback when a specific quant repo is not indexed) |
| `ram_cap_gb` | Conservative memory budget (e.g. `12` for macOS Metal GPU-available pool on 18 GB Macs) |
| `max_context` | Context token cap for memory estimation |
| `min_fit_level` | Minimum acceptable fit (`marginal`, `good`, `perfect`) |
| `max_memory_utilization_pct` | Upper bound on memory usage percentage |
| `min_estimated_tps` | Minimum baseline throughput from `llmfit` |
| `allowed_licenses` | License allowlist (e.g. `["mit", "apache-2.0"]`) |
| `smoke_test` | Prompt, `max_tokens`, and `min_measured_tps` gate for real MLX execution |

## Project Layout

```text
.
├── .github/workflows/llm-hardware-gate.yml
├── configs/policy.example.json
├── demo/
│   ├── README.md
│   ├── good_email_validator.py
│   ├── bad_email_validator.py
│   ├── run_demo.py
│   └── evidence/
│       ├── EVIDENCE.md
│       └── email-validation-evidence.json
├── scripts/check_llm_fit.py
├── cleanup.sh
└── README.md
```

## Email Validation Demo (PASS vs FAIL)

See [`demo/README.md`](demo/README.md) and captured evidence in [`demo/evidence/EVIDENCE.md`](demo/evidence/EVIDENCE.md) for a real end-to-end run using `mlx-community/DeepSeek-Prover-V2-7B-4bit` on Apple M3 Pro (`good_email_validator.py` → `PASS` 12/12, `bad_email_validator.py` → `FAIL` 3/12).
