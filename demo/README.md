# proofgate Email Validation Demo

This directory demonstrates **passing** and **failing** code moving through `proofgate` using:

1. **Deterministic contract checks** (12 email-validation edge cases), and
2. **Real local MLX inference** via `mlx-community/DeepSeek-Prover-V2-7B-4bit` running on Apple Silicon.

## Files

| File | Purpose |
| --- | --- |
| [`good_email_validator.py`](good_email_validator.py) | Proper structural email validator (**12/12 tests → `PASS`**) |
| [`bad_email_validator.py`](bad_email_validator.py) | Intentionally buggy validator (`"@" in email`, **3/12 tests → `FAIL`**) |
| [`run_demo.py`](run_demo.py) | Runs contract checks + local MLX model analysis and writes evidence |
| [`evidence/EVIDENCE.md`](evidence/EVIDENCE.md) | Captured unedited PASS/FAIL evidence from a real run |
| [`evidence/email-validation-evidence.json`](evidence/email-validation-evidence.json) | Machine-readable JSON evidence for CI artifacts |

## How to Run

### Fast mode (no MLX or model download required)

```bash
python3 demo/run_demo.py --all --contract-only
```

### Full mode (uses cached local MLX model in `.sandbox-prover-v2`)

```bash
# Run both examples and regenerate demo/evidence/
.sandbox-prover-v2/.venv/bin/python demo/run_demo.py --all

# Gate a single file (exits 0 on PASS)
.sandbox-prover-v2/.venv/bin/python demo/run_demo.py --target demo/good_email_validator.py

# Gate a single flawed file (exits 1 on FAIL — blocks the CI job)
.sandbox-prover-v2/.venv/bin/python demo/run_demo.py --target demo/bad_email_validator.py
```

### Full mode with another provider (`ollama` or `openai_compat`)

```bash
# Local Ollama
python3 demo/run_demo.py --all --provider ollama --model qwen2.5-coder:7b

# Any OpenAI-compatible gateway (vLLM, LM Studio, llama-server, OpenAI, etc.)
OPENAI_API_KEY=... python3 demo/run_demo.py --all \
  --provider openai_compat \
  --model gpt-4o-mini \
  --base-url https://api.openai.com/v1
```

When you are finished testing locally, run `bash cleanup.sh` from the repo root to delete the entire `.sandbox-prover-v2/` directory (venv, `uv` cache, and Hugging Face model weights).

## Important CI/CD Design Note

The **hard CI exit code (`0` vs `1`)** is driven by the deterministic contract tests (`12/12` vs `3/12`), while `DeepSeek-Prover-V2-7B-4bit` provides the automated invariant diagnosis and Lean 4 specification sketch. For enterprise production gates, always pair LLM reasoning/proof sketches with deterministic tests or a real Lean 4 verifier rather than trusting free-form model text alone.
