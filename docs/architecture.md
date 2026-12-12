# Architecture

DriftGuard prepares Terraform remediation proposals from supplied AWS drift descriptions or JSON events. It combines a Python LangGraph agent with a static browser demo and an optional AWS validation API. It does not continuously discover drift, apply infrastructure, or provide a multi-tenant SaaS service.

## C4 Container View

Solid arrows are the public demo path. Dashed arrows are optional live-agent, persistence, or administrator paths. The LangGraph nodes run inside one Python process, not independently deployed agent services.

```mermaid
flowchart TB
  engineer["Platform or cloud security engineer"]
  reviewer["Infrastructure reviewer"]
  subgraph product["DriftGuard AI system"]
    web["Static web frontend\nHTML, CSS, JavaScript\nCloudflare Pages"]
    api["Demo HTTP API\nAPI Gateway HTTP API"]
    lambda["Fixed-scenario validation worker\nPython + LangGraph\nLambda container"]
    cli["Live / local agent\nPython CLI + LangGraph"]
    tf["Terraform CLI subprocess\nTemporary validation directory"]
    records[("Compact demo run metadata\nDynamoDB on-demand + TTL")]
  end
  llm["OpenAI or Anthropic\nExternal model provider"]
  github["GitHub\nPublic pilot inquiries / remediation PRs"]
  ssm["AWS SSM Parameter Store\nOptional admin key and GitHub token"]
  logs["CloudWatch Logs / optional AWS Budget\nOperational logs and spend alerts"]
  engineer -->|"Explore synthetic fixtures"| web
  tf -.->|"Local recording script bundles fixed-run evidence at build time"| web
  web -->|"Start dry run or poll by ID"| api
  api --> gateway["Dispatch and retrieval Lambda"]
  gateway -->|"Invoke asynchronously"| lambda
  gateway -->|"Admission, leases and polling"| records
  lambda -->|"Fixed responses; real validate with preinitialized provider"| tf
  lambda -->|"10-minute result and 30-day metadata"| records
  lambda -.-> logs
  engineer -.->|"Supplied event, issue or local plan and source"| cli
  cli -.->|"Events only: redacted prompt content"| llm
  cli -.->|"init + validate"| tf
  cli -.->|"Validated, policy-gated PR"| github
  privateHandler["Optional separate private handler"] -.->|"Admin request only"| ssm
  privateHandler -.->|"Optional admin-only sandbox PR"| github
  web -->|"User submits public inquiry on GitHub"| github
  reviewer -->|"Review and merge using own CI / plan"| github
```

The Terraform node represents the child process embedded in the CLI host or Lambda image, not a network service. The public browser cannot access SSM or write PRs.

## Runtime Flow

```mermaid
flowchart LR
  input["Input"] --> decision{"Plan decision"}
  decision -->|"Event or issue only"| triage["Triage"]
  decision -->|"Stop, escalate or reconcile"| endNode["End"]
  decision -->|"Supported literal edit"| remediate["Prepare HCL"]
  triage -->|"Remediation needed"| impact["Impact analysis"]
  triage -->|"No remediation / triage error"| endNode["End"]
  impact -->|"Impact returned"| remediate
  impact -->|"Model failure"| endNode
  remediate -->|"Model failure"| endNode
  remediate --> validate["Terraform validation"]
  validate -->|"Valid"| policy["Built-in policy checks"]
  validate -->|"Retryable failure; budget remains"| remediate
  validate -->|"Terminal error / exhausted attempts"| endNode
  policy -->|"Pass"| pr["Dry-run preview or GitHub PR"]
  policy -->|"Failure; budget remains"| remediate
  policy -->|"Exhausted attempts"| endNode
  pr --> endNode
```

- `driftguard.py` owns structured Pydantic outputs, node errors, bounded correction attempts, subprocess timeouts, PR formatting, and GitHub writes.
- `remediation.py` compares a supplied plan with approved values before entering the graph. Plan mode bypasses the model. Only the fixed correction fixture injects a known bad first draft and retries with the deterministic patch. Other plan patches stop on failure.
- `demo_scenarios.py` defines six synthetic cases. `scripts/export_demo_scenarios.py` generates `site/scenarios.js`; `--check` catches drift between Python and browser fixtures.
- `site/demo-core.js` distinguishes simulation from actual API evidence, rejects incomplete or wrong-scenario responses, aborts slow requests, and blocks inconsistent PR-ready output after failed checks.
- `site/demo.js` handles comparison, scenario deep links, view selection, loading, errors, reset/cancellation, copying evidence, and pilot inquiries. Rendering uses text nodes for backend content.
- Browser mode replays local runs from `site/recordings.js`. The recording script verifies the exact HCL and impact for each scenario. Reports include the CLI version, execution date, HCL digest and command output. Simulation requires an explicit choice after failure.
- Lambda invokes the graph with deterministic responses. The image build initializes shared provider requirements and indexes fixtures by HCL digest. A missing digest blocks validation. The provider is unpacked once per worker; each job uses its own temporary directory, lock file and fresh validation. No public PR credentials are configured.
- The offline `driftguard-review` CLI reads Terraform plan JSON on stdin. It compares refresh drift against planned changes by exact address, without sending resource values to a model or hosted endpoint.

## Deployment Shape

| Layer | Deployment | Important configuration |
| --- | --- | --- |
| Frontend | Cloudflare Pages, static `site/` directory | `site/demo-config.js`; no frontend secrets |
| API / worker | Optional SAM stack, API Gateway + Lambda image | `infra/demo-backend/template.yaml`, bundled Terraform |
| Run metadata | DynamoDB on-demand | 10-minute synthetic results via run ID, 30-day compact metadata |
| Admin credentials | Optional SSM parameters | Read server-side only for sandbox PR requests |
| Observability | CloudWatch logs; optional AWS Budget alerts | 3-day logs, two validation leases, 100 attempts per UTC day, 90s worker timeout |
| Live agent | User-controlled Python process | Model API key, Terraform, scoped GitHub configuration |

The frontend works without the backend. No VPC, NAT gateway, database server, or provisioned compute is required. Budget alerts are notifications, **not a hard $5 spending cap**. Image storage, logs, requests, and traffic can incur charges.

## Data And Trust Boundaries

1. Browser recordings display synthetic fixture data locally. Pilot CTAs open GitHub's issue composer; they do not silently submit a form or store contact details.
2. The gateway accepts a scenario and disabled PR flag, returning HTTP 202 and a random ID. Polling by that ID retrieves only the corresponding synthetic report until expiry. Compact metadata is separate. TTL deletion is asynchronous.
3. Live agent prompts go to the configured LLM provider after pattern-based redaction. Redaction does not guarantee removal of all sensitive data.
4. Terraform runs with timeouts and an allowlisted environment. Backend initialization and module downloads are disabled. Only the official AWS provider is allowed for installation. This is **not a hardened sandbox**: filesystem and network access remain possible.
5. Terraform validate checks configuration consistency, not the actual AWS baseline or safety of a deployment. The built-in policy scanner is narrow and pattern-based. A reviewer must inspect resource/state alignment, a plan, organization policies, and operational consequences.
6. Writes are opt-in. Standalone proposals require a new path. Plan patches require matching source bytes at the base commit; only that file is updated on the draft branch. Neither changes state.

## Decisions And Verification

See [ADRs](adrs/README.md) for the reasoning behind this shape and [verification notes](verification.md) for the latest checks. Screenshots show a replay of a local run, not a deployed Lambda invocation.
