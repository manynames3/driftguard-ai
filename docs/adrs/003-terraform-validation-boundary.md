# ADR 003: Terraform Subprocess Validation In Temporary Directories

**Status:** Accepted; documents existing implementation.

## Context

Generated HCL needs actual provider/schema validation, command output, and failure feedback. Running it against the user's deployment state would add unnecessary risk.

## Decision

Write HCL to a temporary directory, use an isolated home and allowlisted environment, run `terraform init -backend=false -get=false` and `terraform validate` with per-command timeouts, and capture return codes/stdout/stderr. Restrict provider installation to hashicorp/aws.

## Consequences

- Genuine Terraform errors can drive bounded self-correction.
- Temporary files are removed after execution; Terraform CLI must be installed or bundled.
- Provider initialization may need network access and dominate latency.
- This is not hardened isolation: providers and HCL can still access files or the network. Public Lambda input is restricted to known fixtures.
- Terraform validation does not substitute for a plan, state alignment, policy scanning, or operational review.
