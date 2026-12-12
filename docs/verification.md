# Verification Record

Recorded on 2026-12-12. The local browser preview was also tested against the deployed AWS API.

## Automated Checks

| Check | Result |
| --- | --- |
| `python -m pytest` in an isolated environment with project requirements | 47 passed; Terraform installed, no skips |
| Installed CLI | Built and installed the package; `driftguard --help` passed outside the checkout |
| `node --test tests/frontend.test.cjs` | 13 passed, including polling, cancellation and dry-run write rejection |
| `python3 scripts/export_demo_scenarios.py --check` | Export matches canonical Python scenarios |
| JavaScript syntax checks | Frontend scripts parse successfully |
| `git diff --check` | No whitespace errors |
| `python scripts/verify_demo_backend.py` | All three scenarios returned real Terraform success, compliant built-in checks, and dry-run PR previews; no PR created |
| Live AWS API | S3, SSH and RDS returned successful validation, passing policy checks and matching report downloads. No PRs created. |

The local adapter check runs Terraform init/validate on the host. The separate live check submits three dry runs to the deployed stack, polls each job to completion and verifies run IDs, HCL and downloads. Neither establishes that applying a fixture is safe.

## Browser Checks

An isolated headless Chrome session exercised:

- S3, security group, and RDS recordings; all four evidence views, report downloads and reset.
- Homepage and RDS demo at 1440x900, 1920x1080, 390x844, and 320x568.
- No body horizontal overflow, clipped controls/headings, or missing images at those sizes.
- Existing local navigation routes, in-page anchors, and prefilled GitHub inquiry destinations.
- No console/page errors during normal browser flows.
- Controlled API fixtures for successful evidence, failed check gates, malformed responses, HTTP 429, explicit simulated fallback, and late-response cancellation after reset.

The API fixtures exercise frontend behavior; they are **not** actual Lambda execution evidence. Detailed results are in [browser-checks.json](screenshots/browser-checks.json).

## Screenshots

The images are actual browser captures of the revised interface. The demo shows a recorded Terraform 1.14.9 run, not a live backend.

![Homepage on desktop](screenshots/landing-desktop.png)

![S3 recorded check evidence](../site/assets/demo-evidence.png)

[Mobile homepage](screenshots/landing-mobile.png) and [mobile RDS evidence](screenshots/demo-mobile.png) show the narrow-layout checks.

## Repeat The Checks

Use the README setup and test commands. For the optional local integration check:

```bash
python3 scripts/verify_demo_backend.py
```

This command needs Terraform and network access to install the AWS provider. It forces dry-run/disabled PR creation and disables DynamoDB record writes. Use `--record` to replace the bundled transcripts only after successful checks. Review generated output before publishing.

Browser QA uses Playwright as a temporary development tool; it is not a frontend or production dependency:

```bash
npm install --prefix /tmp/driftguard-browser-tools playwright
python3 -m http.server 4176 --bind 127.0.0.1 --directory site
# In another terminal, with Google Chrome installed:
DRIFTGUARD_PLAYWRIGHT_MODULE=/tmp/driftguard-browser-tools/node_modules/playwright/index.mjs \
  node scripts/verify_frontend.mjs
```

The script refreshes the screenshots and browser results without using hosted capacity. To check the published site and consume three live validations, use the same Playwright environment variable with `node scripts/smoke_live.mjs`.

## Unverified Or Unchanged Boundaries

- Publication is separate from this verification record. GitHub commit history and Cloudflare Pages deployment history identify the published revision.
- GitHub About description, homepage, and topics were updated separately through authenticated GitHub CLI access.
- Real model generation quality, private onboarding, billing and production repository patch safety were not verified by these checks.
- Repowise could not refresh the recovered checkout because it has no local index/sync state. Architecture records were checked against the source. To establish a local wiki, run `repowise init --yes` in the repository root.
