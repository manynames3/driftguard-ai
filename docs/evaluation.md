# Evaluation and operational evidence

## Six public dry runs

The [release snapshot](../site/operational-results.json) records one sequential Chrome run per synthetic case against the deployed AWS endpoint from a local preview. Browser time includes the click, dispatch, polling and render. Worker time is measured by the handler. No scheduled probes, real AWS findings, model calls or GitHub writes are involved.

| Case | Decision | Worker | Browser |
| --- | --- | ---: | ---: |
| S3 | Standalone draft passed | 44.89 s | 50.97 s |
| Public SSH | Standalone draft passed | 5.32 s | 9.06 s |
| RDS resize | Standalone draft passed | 5.24 s | 9.06 s |
| Existing code correct | No PR; checks skipped | 0.013 s | 3.88 s |
| Invalid draft | Rejected, corrected patch passed | 10.42 s | 14.36 s |
| RDS replacement | Blocked; checks skipped | 0.013 s | 3.82 s |

The retry deliberately injects an undeclared variable. The error is real; the correction uses the approved literal values, not live AI. One observation per case does not establish uptime, typical latency, or remediation accuracy.

Run [the public smoke test](../scripts/smoke_live.mjs) using the [Chrome setup](verification.md). This uses six daily slots. Set `DRIFTGUARD_RECORD_METRICS=1` to replace the snapshot only after all checks pass. Review the measured values before publishing.

## Offline model experiment

Can a small model independently route a short finding? [All 18 predictions](../site/model-evaluation.json) are included, including failures. These are hand-written, balanced examples with three per label, not a customer dataset. They test routing, not HCL generation, OpenAI/Anthropic performance or the accuracy of the production rules.

1. Greedy text generation (16 tokens, thinking off, trimmed lowercase exact match): **2/18**. Explanations attached to a correct label count as incorrect.
2. After observing formatting errors, a second protocol restricted the next token to six label choices: **7/18**. This reuses the same cases, not a holdout. It missed every patch and destructive block. A low false-patch count is not evidence of safety when the model never selects patch.

This experiment does not authorize any action. The plan workflow uses explicit rules and fails closed on unsupported edits.

Reproduce on Apple Silicon in a separate environment. The first run downloads the pinned Qwen3-1.7B-4bit snapshot. No model server or cloud inference is required. Versions, revision and per-case timings are in the JSON. Hardware differences can affect decoding and timings.

```bash
python3 -m venv /tmp/driftguard-eval
/tmp/driftguard-eval/bin/pip install mlx==0.32.5 mlx-lm==0.32.2 transformers==5.27.1
/tmp/driftguard-eval/bin/python scripts/evaluate_model.py --model-dir /tmp/driftguard-eval/model
```

## Idle cost

The static evidence costs no Lambda invocations to display. The demo uses on-demand Lambda and DynamoDB, API Gateway and short-lived logs. At release, summed image sizes were 2.33 GB, roughly $0.23 per month at [ECR standard pricing](https://aws.amazon.com/ecr/pricing/) before credits or shared-layer savings. Monitor retained images as releases accumulate. Active usage, data transfer and unrelated resources are separate. A budget notification is not a hard cap.
