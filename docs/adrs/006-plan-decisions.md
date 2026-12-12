# ADR 006: Decide Before Drafting

**Status:** Accepted

## Context

An out-of-band change does not establish that Terraform source is wrong. The current plan may already restore the approved value or may destroy a resource.

## Decision

Compare a complete plan with an operator-supplied address and baseline locally. Stop before generation on destructive actions, unresolved ownership or intent, emergency changes and existing fixes. Only offer targeted changes for supported literal safety flags. Bind the original file to the base commit by SHA-256 and restrict existing-file writes to the validated patch on a draft branch.

## Consequences

No model sees the supplied plan. Complex HCL and multi-file dependencies may require manual work. File identity does not prove plan freshness or the safety of a full module. Reviewers still need a new plan in CI. Event-only model drafts retain the create-only restriction.
