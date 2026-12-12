# DriftGuard | One-finding evaluation

Keep this worksheet internal. Do not put production data, identifiers, credentials
or private repository links in a public issue. No account connection is required.

## 1. Pick a finding

Choose one: S3 public access controls, a security group SSH rule, or RDS capacity.
Open the matching example and download the review report. The included transcript
is for that synthetic configuration only. It is not a plan for your environment.

- Review owner:
- Which control or change policy defines the intended state?
- In your normal workflow, how many minutes does a comparable draft take?

## 2. Give the report to a reviewer

- [ ] The reviewer can identify exactly what changed without asking the author.
- [ ] The proposed value matches the intended baseline.
- [ ] The reviewer can distinguish a recorded check from a live run.
- [ ] The reviewer can name a reason the change might be unsafe to apply.
- [ ] The report shows the exact HCL, Terraform result and policy result.

For S3, check effective access, not just the four bucket settings. For SSH,
check the admin network and alternate access. For RDS, check capacity and downtime.

## 3. Decide whether to evaluate a private dry run

Use a sanitized example, an approved model and an isolated worker with no cloud
credentials. Leave GitHub writes disabled. Never apply the generated fixture.

- Minutes to prepare a comparable draft, including corrections:
- Which edits did the reviewer require?
- Does the existing Terraform already express the desired state?
- Would this duplicate a resource, require import or trigger replacement?

Stop if validation is missing, the target is ambiguous, or the change is
unnecessary. If existing code is correct, use your normal drift reconciliation
process instead of adding a second declaration. Only advance to a supervised
test repository if the review is faster without skipping any required checks.
