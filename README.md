# DriftGuard AI

DriftGuard AI helps AWS platform teams decide whether drift needs a Terraform PR. Given a plan and an approved baseline, it can skip redundant changes, stop destructive proposals or patch supported S3 and RDS settings. For event-only inputs, a Python LangGraph agent drafts standalone HCL and summarizes risk and cost. Proposals must pass Terraform validation and built-in checks before a draft PR. Your team controls apply.

[Published homepage](https://driftguard-ai.pages.dev) | [Published demo](https://driftguard-ai.pages.dev/demo) | [Architecture and C4](docs/architecture.md) | [ADRs](docs/adrs/README.md)

[Watch a failed check and retry](https://driftguard-ai.pages.dev/demo?scenario=correction) | [No change needed](https://driftguard-ai.pages.dev/demo?scenario=reconcile) | [Blocked replacement](https://driftguard-ai.pages.dev/demo?scenario=replacement) | [Measured results and model failures](docs/evaluation.md)

![DriftGuard homepage](docs/screenshots/landing-desktop.png)

## About

Built for AWS platform and cloud security engineers who work in Terraform and GitHub. The focus is the gap between a drift finding and a proposed change with enough evidence for a human reviewer. It accepts supplied events; it is not a hosted AWS drift-discovery service.

## Tech Stack

| Layer | Implementation |
| --- | --- |
| Agent | Python 3.10+, LangGraph, LangChain, Pydantic |
| Models | OpenAI or Anthropic for live runs; fixed mock responses for demos |
| Validation | Terraform CLI subprocesses with timeouts and captured output |
| GitHub | PyGithub for branches, file writes, PRs; GitHub issues for pilot inquiries |
| Frontend | Plain HTML, CSS, JavaScript; no framework or bundler; Cloudflare Pages |
| Optional backend | AWS SAM, API Gateway HTTP API, Lambda container, Boto3, DynamoDB, SSM, CloudWatch |
| Checks | Pytest, Node's built-in test runner, fixture consistency check |

## Engineering Highlights

- Explicit state transitions and bounded correction attempts rather than an unbounded agent loop.
- Structured model responses, redaction before prompts, and failure gates before GitHub writes.
- Real Terraform errors returned to the remediation node, including timeout and missing-binary outcomes.
- One source of truth for synthetic scenarios; exported browser fixtures are checked against Python.
- Recorded Terraform runs include the CLI version, date, transcript and exact HCL digest. Backend failures never silently become successes.
- Preview by default. Event drafts are create-only. Plan patches check the source digest against the exact base commit before creating a branch.
- Request cancellation, safe text rendering, wrong-scenario response rejection, and blocked PR display when backend checks fail.

## Architecture

The static frontend can replay local recordings or request a fixed AWS dry run. The CLI supports real models for events and deterministic decisions for plans. See the [C4 container diagram and runtime flow](docs/architecture.md), [ADRs](docs/adrs/README.md), and [verification record](docs/verification.md).

## Try It In 60 Seconds

1. Choose **Invalid first draft**. Compare the disabled bucket controls to the approved baseline.
2. Select **Run real validation** or **View recording**. Inspect the corrected diff and both attempts under **Validation**.
3. Download the report. Compare **Existing code is correct** and **Database replacement**: both stop before validation and PR preparation for different reasons.

![Recorded S3 changes, validation exit code and policy result](site/assets/demo-evidence.png)

| Mode | Generation | Checks | GitHub writes |
| --- | --- | --- | --- |
| Browser demo | Fixed fixtures | Recorded local Terraform and policy output; explicitly simulated fallback | None |
| Lambda demo | Six fixed cases | Four validated proposals, two decisions without validation | None |
| Local CLI | Model or mock for events; rules for supplied plans | Real Terraform and built-in checks for proposals | Only with `--create-pr` |

## Who This Is For

- Platform teams using AWS, Terraform, and GitHub.
- Cloud security teams that need faster remediation without skipping review.
- DevOps teams that want drift fixes to land as normal infrastructure pull requests.

## What It Does Today

1. Accepts a plain-English drift description or JSON AWS event.
2. Uses an LLM-backed LangGraph workflow to triage, analyze impact, remediate, validate, and self-correct.
3. Runs `terraform init` and `terraform validate` in a temporary directory.
4. Runs built-in policy checks for obvious unsafe Terraform patterns.
5. Opens a GitHub PR, or renders a PR preview in dry-run mode.

## Requirements

- Python 3.10+
- Terraform CLI on `PATH`
- Network access for `terraform init` when generated HCL needs provider plugins
- OpenAI or Anthropic API key for real runs
- GitHub token for live PR creation

## CLI Quickstart

**Already have a Terraform plan?** Inspect it locally first. Install with `pip install .`, then run:

```bash
terraform show -json change.tfplan | driftguard-review
```

The read-only reviewer compares refresh drift and planned actions at exact module and resource addresses. It flags destructive changes and identifies exact reversions to prior values. It does not infer intent, edit modules or replace a plan review. It prints addresses (including instance keys), not resource attribute values. Never upload plans to public issues; they can contain secrets.

For a local execution with deterministic model responses and real Terraform, without GitHub writes:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python driftguard.py \
  --event examples/s3_public_access_drift.json \
  --dry-run \
  --mock-llm
```

Expected result: a run summary with impact analysis, real Terraform validation output, policy-check output, and a GitHub PR body preview. Provider installation can require network access.

The CLI runs preflight checks before invoking the agent. Missing Terraform, LLM keys, model configuration, or GitHub settings are reported before any live API calls are made.

## Local Plan Review And Patching

Run from the repository root with a complete, refreshed Terraform plan JSON file and an operator-approved baseline. Keep plan data private. This path needs no model key.

```bash
python driftguard.py --plan-json /private/path/plan.json \
  --address aws_s3_bucket_public_access_block.assets \
  --baseline '{"block_public_acls":true}' --source storage.tf --dry-run
```

The CLI compares only the named fields. A plan that already restores them returns `reconcile`; matching values return `no_change`. Deletion or removal anywhere blocks the run. Creation/import, ambiguous evidence and `--emergency` require review. These stops do not invoke Terraform or GitHub. Blocked or unresolved decisions exit nonzero.

Only literal, protective booleans on unindexed root resources are patchable: the four S3 public access blocks, RDS deletion protection and RDS public accessibility. The source must match the planned literals and validate as an isolated file. No module traversal, lifecycle overrides, dynamic settings or automatic state edits. A dry run prints a zero-context diff without changing the working tree. Explicit `--create-pr` uses the supplied source path and requires identical base file bytes. Validate the full module and inspect a fresh plan in CI.

## Real LLM Dry Run

```bash
cp .env.example .env
# Edit .env with your model provider and API key.

python3 driftguard.py \
  --event examples/s3_public_access_drift.json \
  --dry-run
```

## Live GitHub PR Run

Use a test repository with draft PR support and a new file path. The CLI and Python entry point now default to a preview. A live run generates a new proposal; it does not publish a previously approved dry run.

```bash
python3 driftguard.py \
  --event examples/s3_public_access_drift.json --create-pr
```

Live PR creation requires:

- `GITHUB_TOKEN`
- `GITHUB_REPOSITORY`
- `GITHUB_BASE_BRANCH`
- `GITHUB_TERRAFORM_FILE_PATH`

For production, use a least-privilege GitHub App installation token instead of a broad personal access token.

## Environment Variables

See [.env.example](.env.example).

Important variables:

- `DRIFTGUARD_LLM_PROVIDER`: `openai` or `anthropic`
- `DRIFTGUARD_LLM_MODEL`: approved model name
- `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`
- `GITHUB_TOKEN`: token with branch, contents, and pull request permissions
- `GITHUB_REPOSITORY`: `owner/repo`
- `GITHUB_BASE_BRANCH`: default branch, usually `main`
- `GITHUB_TERRAFORM_FILE_PATH`: new relative `.tf` file to create; defaults to `main.tf`

## Safety Model

DriftGuard does not auto-apply infrastructure changes. It produces reviewable PRs.

Current safety controls:

- Common secret patterns and account IDs are redacted before LLM prompts; this is not comprehensive DLP.
- Terraform runs in a temporary directory. This is not a hardened sandbox for arbitrary HCL.
- Obvious unsafe Terraform patterns are blocked before PR creation.
- Validation and policy failures are fed back into the remediation loop.
- Dry-run mode renders a PR preview without writing to GitHub.

See [SECURITY.md](SECURITY.md) for security boundaries and production guidance.

Terraform validate does not establish deployment safety. Review a plan, resource/state alignment, operational impact, and organization-specific policies. Only the plan workflow supports targeted edits. RDS examples are not production rollback instructions. Run HCL only on isolated workers without sensitive files or cloud access.

Browser recordings use synthetic data locally. Live validation sends the scenario name and `create_pr: false`, then polls by run ID. Synthetic results expire after 10 minutes, compact records after 30 days and CloudWatch logs after 3 days. DynamoDB deletion is asynchronous. Live CLI runs send redacted prompt content to the model provider. Pilot inquiries are public GitHub issues; do not include secrets or private identifiers.

## CLI Usage

```bash
python3 driftguard.py --help
```

Common options:

- `--event path.json`: load a drift event fixture or production event payload.
- `--issue "description"`: run from a plain-English issue description.
- `--dry-run`: generate a PR preview only (default). Use `--create-pr` to opt in to a draft PR.
- `--mock-llm`: use deterministic demo responses.
- `--json`: print final graph state as JSON.

## Testing

```bash
pip install -r requirements-dev.txt
pytest
node --test tests/frontend.test.cjs
python3 scripts/export_demo_scenarios.py --check
git diff --check
```

Terraform-dependent tests are skipped when the Terraform CLI is missing. Node 18+ is needed for the frontend tests; the deployed site needs no Node runtime. After changing `demo_scenarios.py`, regenerate the browser fixtures with `python3 scripts/export_demo_scenarios.py`.

## Demo Talk Track

Use this flow when showing DriftGuard to users or hiring managers:

1. "DriftGuard prepares Terraform proposals with evidence. Your team reviews the plan and controls apply."
2. Open the browser demo. "This is a synthetic S3 event: public access controls moved away from the private baseline."
3. Run the scenario and open Terraform. "Here is the proposed HCL; existing resource addresses and state still need reconciliation."
4. Open Validation. "This run ID links the fresh Terraform check to the report. The model responses are fixed; live inference is a separate CLI path."
5. Open PR preview. "The reviewer gets impact, rationale, and check evidence. Failed checks block PR preparation."
6. Show the security group or RDS example. "A pilot evaluates one agreed baseline in a sandbox before any supervised GitHub writes."
7. For technical review, show the [architecture](docs/architecture.md), [ADRs](docs/adrs/README.md), and failure-contract tests.

## Sales Landing Page

The static landing page lives at [site/index.html](site/index.html). It is aimed at platform and cloud security teams evaluating a focused drift-remediation pilot.

The [browser demo](site/demo.html) supports `?scenario=` with `s3`, `security-group`, `rds`, `reconcile`, `correction` or `replacement`. To refresh bundled evidence, run `python scripts/verify_demo_backend.py --record` after exporting fixtures, then run the Node tests. [CI](.github/workflows/verify.yml) checks the installed CLI, tests, fixtures and all six outcomes.

For local review, open `site/index.html` in a browser, or serve it with `python3 -m http.server 4176 --bind 127.0.0.1 --directory site` and visit `http://127.0.0.1:4176`. The "Open a pilot inquiry" CTA opens a prefilled issue draft in the existing GitHub repository. Submission, confirmation, and replies happen on GitHub; there is no signup or billing claim.

The [AWS backend](infra/demo-backend) uses API Gateway, two on-demand Lambda functions and DynamoDB. It limits validation to two concurrent jobs and 100 attempts per UTC day. Budget alerts do not impose a hard spending cap; image storage, traffic and logs still cost money.

## Frontend Deployment

The Cloudflare Pages frontend serves the static files from `site/`.

```bash
wrangler pages deploy site --project-name driftguard-ai --branch main
```

After deploying the AWS backend, set `window.DRIFTGUARD_DEMO_API_URL` in [site/demo-config.js](site/demo-config.js) to the CloudFormation `DemoApiUrl` output and redeploy the frontend. A blank URL uses recorded dry runs. Failed API requests show an error with retry and an explicit simulated-example option; they do not silently pass validation.

## Project Structure

```text
driftguard.py                 Agent graph, Terraform commands, policy and GitHub gates
plan_review.py                Offline comparison of plan actions against refresh drift
demo_scenarios.py             Authoritative fixed demo fixtures
lambda_function.py           Fixed-scenario API adapter and optional run records
demo_gateway.py              Public queueing, result polling and worker entry points
site/                        Homepage, demo, shared contract and generated fixtures
scripts/export_demo_scenarios.py
infra/demo-backend/           SAM template, Lambda Dockerfile, deployment guide
tests/                       Agent/API tests and Node frontend contract tests
docs/architecture.md          C4 diagram, runtime flow, data and deployment boundaries
docs/adrs/                   Architecture decision records
docs/screenshots/            Actual rendered product captures
```

## Production Boundary

The current scope is a supervised technical evaluation. Broad paid adoption needs tenant authentication, private onboarding, production ingestion, repository-aware patches, a stronger policy scanner, customer-accessible audit history, billing, and abuse controls. DynamoDB metadata is not a tenant history UI. No customer counts, compliance certifications, or measured time/cost savings are claimed.
