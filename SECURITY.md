# Security Boundary

DriftGuard AI is designed to create reviewable Terraform pull requests, not to apply infrastructure changes.

## Current Controls

- No `terraform apply` path exists.
- Drift event text and AWS event payloads are redacted before LLM prompts.
- Terraform uses a temporary directory and home, a small environment allowlist, AWS-only provider installation, and `init -backend=false -get=false`. Operator tokens and Terraform argument overrides are not forwarded.
- Built-in policy checks block obvious unsafe HCL before PR creation.
- PR creation is skipped if validation fails, policy checks fail, or an upstream LLM step fails.
- Dry-run mode renders the PR body without writing to GitHub.

## Known Limitations

- Built-in policy checks are intentionally narrow and should not be treated as complete cloud security coverage.
- Redaction covers common secret and AWS account patterns, but production deployments should add organization-specific data-loss-prevention rules.
- The current GitHub integration supports token-based authentication. Paid deployments should use a least-privilege GitHub App installation token.
- The gateway returns fixed synthetic results by random run ID for ten minutes. DynamoDB expiry is asynchronous. Separate compact metadata has a 30-day TTL. This is not a private customer history service.
- A temporary directory is not hardened isolation. HCL functions and provider processes may still access host files or the network. Use disposable, credential-free workers for generated configurations. Only fixed fixtures are accepted by the public API.
- Terraform validate does not prove a deployment is safe. Review a plan, resource/state alignment, and operational impact before applying through your own workflow.
- The browser replays dated local output, not fresh validation. Simulation is an explicit fallback after errors. Downloaded reports contain synthetic examples, not attestations.
- The CLI defaults to preview. Event drafts only add new files. Plan patches can update a supported file in a new branch after comparing its SHA-256 with the base commit. Use only trusted inputs in isolated workers. Plans, source files and Terraform diagnostics may include secrets: keep them private and review output before enabling GitHub writes. Never target repositories with automatic apply on PRs. Inspect the reported branch before retrying a failed write.
- Pilot inquiries are public GitHub issue drafts. Do not submit credentials, account IDs, private repository URLs, or production data there.

## Production Recommendations

- Add Checkov, tfsec, or OPA policy packs before customer use.
- Use GitHub App auth with repository-scoped permissions.
- Store run history, prompts, redacted inputs, validation results, policy results, and PR URLs.
- Add structured logging and alerting for failed runs.
- Do not store full prompts or infrastructure data without an explicit retention and access policy. Compact demo records and short-lived logs already exist in the optional stack.
- Keep `DRIFTGUARD_DISABLE_PR_CREATION=true` in any environment that should never write to GitHub.
