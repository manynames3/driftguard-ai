# DriftGuard Demo Backend

This backend is designed for a near-zero-idle-cost public demo:

- Cloudflare Pages serves the static frontend.
- API Gateway HTTP API receives `POST /api/demo/run`.
- Lambda runs the fixed demo scenario through the real DriftGuard graph.
- Terraform runs inside the Lambda container image.
- DynamoDB stores compact run history with TTL.
- Route throttling, two concurrent validation leases, a daily quota and optional budget alerts.

The public API accepts only six fixed scenarios: `s3`, `security-group`, `rds`, `reconcile`, `correction` and `replacement`. The last three use synthetic plan data. Reconciliation and replacement return `decision_only` without validation. Correction permits two 30-second validation attempts within the 90-second worker timeout. The first must fail on the fixture's missing variable. No user-supplied plan or source reaches this service.
It uses deterministic mock LLM output. The image build initializes the shared
provider requirements. Lambda matches the exact HCL digest, unpacks the provider
once per worker, reuses the lock file and runs a fresh `terraform validate` per job.

The frontend shows recorded local runs when no endpoint is configured. A backend failure is shown
as an error; simulation is a separate user choice, not an automatic successful fallback.
Validation checks configuration consistency, not deployment safety. See the
[architecture and data boundaries](../../docs/architecture.md).

## Prerequisites

- AWS CLI authenticated to the account you want to use.
- A private ECR repository in the same region as Lambda.
- Docker running locally.
- A budget alert email address if you want the stack to create the `$5` monthly budget.

## Deploy

From the repository root:

```bash
export AWS_DEFAULT_REGION=us-east-1
REGISTRY="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.$AWS_DEFAULT_REGION.amazonaws.com"
REPO=driftguard-demo-backend
TAG="$(git rev-parse --short HEAD)"
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
docker build --platform linux/amd64 --provenance=false -f infra/demo-backend/Dockerfile -t "$REGISTRY/$REPO:$TAG" .
docker push "$REGISTRY/$REPO:$TAG"
DIGEST="$(aws ecr describe-images --repository-name "$REPO" --image-ids imageTag="$TAG" --query 'imageDetails[0].imageDigest' --output text)"
aws cloudformation deploy --template-file infra/demo-backend/template.yaml \
  --stack-name driftguard-demo-backend \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    DemoImageUri="$REGISTRY/$REPO@$DIGEST" \
    CorsAllowedOrigin=https://driftguard-ai.pages.dev \
    ReservedConcurrency=0 LambdaMemorySize=3008 LambdaTimeoutSeconds=90
```

Copy the `DemoApiUrl` output into [site/demo-config.js](../../site/demo-config.js):

```js
window.DRIFTGUARD_DEMO_API_URL = "https://example.execute-api.us-east-1.amazonaws.com/api/demo/run";
```

Then redeploy the frontend:

```bash
wrangler pages deploy site --project-name driftguard-ai --branch main
```

## Test The API

```bash
RUN_ID=$(curl -fsS "$DEMO_API_URL" \
  -H "content-type: application/json" \
  -d '{"scenario":"security-group","create_pr":false}' | jq -er .run_id)
curl -fsS "$DEMO_API_URL" -H "content-type: application/json" \
  -d "$(jq -nc --arg run_id "$RUN_ID" '{run_id:$run_id}')" | jq .
```

The first request returns HTTP 202. Repeat **only the second request** every
2.5 seconds while pending, up to two minutes. HTTP 200 can still mean blocked:
inspect status, validation output and policy before trusting a preview. A result
expires after ten minutes; database deletion is asynchronous.

## Optional Sandbox PR Creation

The public gateway rejects PR creation even with an admin key. The following
only applies to a separately managed, private invocation of
`lambda_function.handler`, not the public stack. Use a test repository with
draft PR support and a new file path for standalone proposals. Existing files block standalone writes. Keep plan fixtures dry-run only; the correction fixture targets a matching main.tf.

1. Store an admin key:

   ```bash
   aws ssm put-parameter \
     --name /driftguard/demo/admin-key \
     --type SecureString \
     --value "replace-with-long-random-value" \
     --overwrite
   ```

2. Store a least-privilege GitHub token for a sandbox repo:

   ```bash
   aws ssm put-parameter \
     --name /driftguard/demo/github-token \
     --type SecureString \
     --value "github_pat_or_app_installation_token" \
     --overwrite
   ```

3. On a **separate private test stack**, add `GitHubRepository=owner/test-repo GitHubBaseBranch=main GitHubTerraformFilePath=proposal.tf` to the deploy parameters. With an empty repository parameter the function has no SSM access. Never add an admin key to the frontend.

4. Invoke that private handler with a fixed scenario, a boolean `create_pr: true` and the admin key in the `x-driftguard-demo-key` header. Never expose this handler through the public gateway.

## Cost Controls

- Lambda has no idle compute cost.
- API Gateway HTTP API has no meaningful idle cost.
- DynamoDB is on-demand and stores compact records with TTL.
- CloudWatch log retention is 3 days.
- API Gateway targets one request per second with a burst of three. Conditional DynamoDB leases allow two validation jobs and 100 attempts per UTC day. Leases expire after 130 seconds if a worker dies. Requests above capacity receive HTTP 429.
- The example omits reserved concurrency for low-quota accounts. The template defaults to two reserved executions if the override is omitted. Worker leases limit validation work, not total Lambda invocations.
- The gateway has a 15-second timeout. The worker has 90 seconds, including up to 30 seconds per Terraform validation. Neither uses provisioned concurrency.
- The optional budget sends alerts at 20%, 60%, and 100% of the `$5/month` default.

Add `BudgetEmail=you@example.com MonthlyBudgetLimit=5` only if an additional account-level alert is needed. Budget alerts do not enforce a spending ceiling. Traffic, container image storage,
logs, and API requests can still incur charges. Cancelling polling does not cancel a running worker.

Avoid adding a VPC, NAT Gateway, RDS database, always-on ECS service, or load balancer to
this demo path. Those are the common ways to break the idle-cost target.
