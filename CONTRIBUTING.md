# Contributing to `proofgate`

Thanks for contributing! Keep changes minimal, readable, and easy for teams to copy into their own CI/CD pipelines.

## Local Development

```bash
# Run unit tests (stdlib + pytest only, no GPU or model download required)
pytest

# Run the fast contract-only demo (exits 0 when good=PASS and bad=FAIL)
python3 demo/run_demo.py --all --contract-only

# Run the llmfit policy gate (requires `llmfit` on PATH)
python3 scripts/check_llm_fit.py --policy configs/policy.example.json
```

## Guidelines

1. **Keep `scripts/check_llm_fit.py` stdlib-only** so adopters can run it without installing extra packages in CI.
2. **Never commit model weights, `.sandbox-prover-v2/`, tokens, or local machine paths.**
3. **Add/update tests in `tests/`** for any policy check or demo validator change.
4. **Update documentation** (`README.md` or `demo/README.md`) when adding CLI flags or policy fields.
5. **Preserve isolated cleanup:** any new smoke-test runner must support a self-contained cache/sandbox path and delete cleanly with `bash cleanup.sh` or CI `if: always()`.
