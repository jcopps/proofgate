# Security Policy

## Reporting a Vulnerability

Please do not open public issues for security vulnerabilities. Report them privately via [GitHub Security Advisories](https://github.com/jcopps/proofgate/security/advisories/new).

## Supply-Chain & CI/CD Hardening Notes

When adopting `proofgate` in an enterprise environment:

1. **Verify binary checksums:** The workflow verifies the `llmfit` release archive against its official `.sha256` file before execution.
2. **Pin third-party GitHub Actions to commit SHAs** in production forks rather than mutable tags (e.g., `@v4`). `.github/dependabot.yml` is included to keep action versions current.
3. **Use least-privilege tokens:** The default workflow requests `permissions: contents: read` only.
4. **Ephemeral caches on self-hosted runners:** Smoke tests write `HF_HOME` and `UV_CACHE_DIR` inside `${{ runner.temp }}` and remove them in an `if: always()` step so model weights and caches do not leak across jobs.
5. **License gating:** Configure `allowed_licenses` in your policy JSON to block unapproved model licenses before weights are downloaded.
6. **Untrusted model output:** Treat LLM-generated verdicts and Lean 4 proof sketches as advisory diagnostics only; rely on deterministic tests or a real formal verifier for the hard merge gate.
