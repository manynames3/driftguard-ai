/* Shared evidence and API contract for the homepage and scenario runner. */
(function () {
  "use strict";
  const scenarios = window.DRIFTGUARD_SCENARIOS;
  const previewMode = "browser-simulation";
  const recordedMode = "recorded-terraform";

  function getScenario(key) {
    if (!Object.hasOwn(scenarios, key)) throw new Error("Unknown drift scenario.");
    return scenarios[key];
  }

  function pilotUrl(key) {
    const title = key ? `Pilot inquiry: ${getScenario(key).title}` : "Pilot inquiry: AWS drift remediation";
    const url = new URL("https://github.com/manynames3/driftguard-ai/issues/new");
    url.searchParams.set("title", title);
    url.searchParams.set("body", "## Pilot scope\n\nFirst drift scenario: " +
      (key ? getScenario(key).title : "S3, security group, or RDS") +
      "\n\n## Evaluation outcome\n\nA reviewer can inspect the proposed HCL, understand the impact, and see validation evidence.\n\n## Non-sensitive team context\n\n<!-- This issue is public. Do not include credentials, account IDs, private repository URLs, or production data. -->\n");
    return url.href;
  }

  function simulatedRun(key) {
    const scenario = getScenario(key);
    if (scenario.plan) throw new Error("Plan decisions cannot be simulated.");
    const validation = "SIMULATED EXAMPLE - Terraform was not executed in this browser.\n\nExpected output from a successful validate run:\nSuccess! The configuration is valid.";
    const policy = "SIMULATED EXAMPLE - policy checks were not executed.\nThe fixed fixture illustrates a passing built-in policy result.";
    return {
      mode: previewMode, status: "simulated_preview",
      scenario: { key, title: scenario.title },
      triage: { category: scenario.triage_category, severity: scenario.severity, reason: scenario.triage_reason },
      impact_summary: scenario.impact_summary,
      terraform: { hcl: scenario.terraform_hcl, is_valid: null, validation_output: validation, validation_errors: "" },
      policy: { is_compliant: null, output: policy, errors: "" },
      pull_request: {
        preview_body: `## DriftGuard AI - simulated PR preview\n\nThis example was not validated by Terraform. No PR was created.\n\n### Impact summary\n\n${scenario.impact_summary}\n\n### Reason for the fix\n\n${scenario.reason_for_fix}\n\n### Terraform validate (simulated)\n\n\`\`\`text\n${validation}\n\`\`\`\n\n### Policy checks (simulated)\n\n${policy}\n\n### Review required\n\nReconcile with existing resources and state, run a plan in your own CI, and review operational impact before applying.`,
        url: "", created: false,
      },
    };
  }

  function checkDecision(key, decision) {
    const expected = { reconcile: "reconcile", replacement: "block", correction: "patch" }[key];
    if (!expected) return;
    if (decision?.strategy !== expected || decision.address !== getScenario(key).address ||
        !decision.reason?.trim() || !Array.isArray(decision.failed_checks) ||
        (expected === "patch" ? (!decision.patch?.startsWith("--- a/main.tf") ||
          decision.failed_checks.length !== 1 || !decision.failed_checks[0].includes("missing_control")) :
          (decision.patch || decision.failed_checks.length))) {
      throw new Error("Decision evidence does not match this fixture.");
    }
  }

  function recordedRun(key) {
    const scenario = getScenario(key);
    const archive = window.DRIFTGUARD_RECORDINGS;
    const record = archive?.scenarios?.[key];
    checkDecision(key, record?.decision);
    if (scenario.plan && !scenario.terraform_hcl) {
      if (!archive.recorded_at || record.hcl || record.preview || record.validation) throw new Error("Inconsistent recording.");
      return {
        mode: recordedMode, status: "decision_only", decision: record.decision,
        source: "Recorded local decision / " + archive.recorded_at.slice(0, 10) + " UTC",
        scenario: { key, title: scenario.title },
        terraform: { is_valid: false, hcl: "", validation_output: "" },
        policy: { is_compliant: false, output: "" },
        pull_request: { created: false, url: "", preview_body: "" },
      };
    }
    if (!record || record.hcl?.trim() !== scenario.terraform_hcl.trim() ||
        !record.preview?.includes(scenario.impact_summary) ||
        !(scenario.plan ? record.preview.includes(record.decision.reason) :
          record.preview.includes(scenario.reason_for_fix) && record.preview.includes(scenario.triage_reason)) ||
        !record.validation?.includes("terraform validate") ||
        !record.policy || !archive.recorded_at || !archive.terraform_version) {
      throw new Error("The recorded evidence is missing or does not match this fixture.");
    }
    const source = "Recorded local dry run / Terraform " + archive.terraform_version +
      " / " + archive.recorded_at.slice(0, 10) + " UTC";
    return {
      mode: recordedMode, status: "recorded_preview", source, sha256: record.sha256, decision: record.decision,
      scenario: { key, title: scenario.title },
      triage: { category: scenario.triage_category, severity: scenario.severity, reason: scenario.triage_reason },
      impact_summary: scenario.impact_summary,
      terraform: { hcl: record.hcl, is_valid: true, validation_output: record.validation },
      policy: { is_compliant: true, output: record.policy },
      pull_request: { created: false, url: "", preview_body: "> " + source + ". Synthetic input. No PR created.\n\n" + record.preview },
    };
  }

  function reviewReport(run) {
    const fixture = getScenario(run.scenario.key);
    const detail = fixture.aws_event.detail;
    const changes = Object.keys(detail.expected).filter(k => detail.expected[k] !== detail.actual[k]);
    const header = [
      "# " + fixture.title,
      run.source || (run.mode === previewMode ? "Simulation only. Terraform was not executed." : "Live run / " + run.run_id),
      "Synthetic event and fixed model responses. No PR or apply. Review resource addresses, state and a plan.",
      "## Observed vs expected",
      changes.map(k => "- " + k + ": " + detail.actual[k] + " -> " + detail.expected[k]).join("\n"),
    ];
    if (fixture.plan) header.push("## " + run.decision.address, run.decision.reason,
      "~~~json\n" + JSON.stringify(fixture.plan, null, 2) + "\n~~~");
    if (run.status === "decision_only") return [...header,
      "Terraform validation and policy checks skipped. No PR created."].join("\n\n");
    if (run.decision?.patch) header.push("## First attempt failed", "~~~text\n" + run.decision.failed_checks[0] + "\n~~~",
      "## Corrected diff", "~~~diff\n" + run.decision.patch + "\n~~~");
    return [
      ...header,
      "## Proposed main.tf" + (run.sha256 ? "\n\nSHA-256 of HCL: " + run.sha256 : ""),
      "~~~hcl\n" + run.terraform.hcl + "\n~~~",
      "## Command output", "~~~text\n" + run.terraform.validation_output + "\n~~~",
      "## Policy", run.policy.output,
      "## PR preview", run.pull_request.preview_body,
    ].join("\n\n");
  }

  function parseBackendRun(payload, key) {
    // HTTP 200 alone is not evidence that validation or PR preparation succeeded.
    const valid = payload && payload.mode === "lambda-real-terraform-validate" &&
      payload.scenario?.key === key && typeof payload.run_id === "string" && payload.run_id.trim() !== "" &&
      typeof payload.triage?.severity === "string" && typeof payload.triage?.category === "string" &&
      typeof payload.triage?.reason === "string" && typeof payload.impact_summary === "string" &&
      typeof payload.terraform?.is_valid === "boolean" &&
      typeof payload.terraform?.hcl === "string" &&
      typeof payload.terraform?.validation_output === "string" &&
      typeof payload.policy?.is_compliant === "boolean" &&
      typeof payload.pull_request?.preview_body === "string";
    if (!valid) throw new Error("The validation service returned an incomplete result.");
    const result = { ...payload, pull_request: { ...payload.pull_request } };
    if (payload.pull_request.url || payload.pull_request.created !== false) {
      throw new Error("The dry run returned an unexpected PR link or write status.");
    }
    if (payload.status === "decision_only" || key === "reconcile" || key === "replacement") {
      checkDecision(key, payload.decision);
      if (!["reconcile", "replacement"].includes(key) || payload.status !== "decision_only" ||
          payload.terraform.is_valid || payload.terraform.hcl || payload.terraform.validation_output ||
          payload.terraform.validation_errors || payload.policy.is_compliant || payload.policy.output ||
          payload.policy.errors || payload.pull_request.preview_body || payload.pull_request.error) {
        throw new Error("Unexpected Terraform or PR evidence on a decision-only run.");
      }
      return result;
    }
    if (payload.status !== "dry_run_ready" || !payload.terraform.is_valid || !payload.policy.is_compliant ||
        payload.terraform.validation_errors || payload.policy.errors || payload.pull_request.error) {
      result.status = "blocked";
      result.pull_request = { ...result.pull_request, preview_body: "", url: "", created: false };
    } else if (!payload.terraform.validation_output.trim() || !payload.policy.output?.trim() ||
               !payload.pull_request.preview_body.trim() ||
               payload.terraform.hcl.trim() !== getScenario(key).terraform_hcl.trim()) {
      throw new Error("The validation evidence is incomplete or does not match the expected Terraform.");
    }
    if (result.status === "dry_run_ready") checkDecision(key, payload.decision);
    return result;
  }

  function configuredApiUrl() {
    const value = String(window.DRIFTGUARD_DEMO_API_URL || "").trim();
    if (!value) return "";
    const url = new URL(value);
    const local = ["127.0.0.1", "localhost"].includes(url.hostname);
    if (url.protocol !== "https:" && !(local && url.protocol === "http:")) {
      throw new Error("The validation API must use HTTPS, or HTTP on localhost.");
    }
    return url.href;
  }

  function waitForPoll(signal) {
    return new Promise((resolve, reject) => {
      if (signal.aborted) return reject(new DOMException("Aborted", "AbortError"));
      const stop = () => {
        clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      };
      const timer = setTimeout(() => {
        signal.removeEventListener("abort", stop);
        resolve();
      }, 2500);
      signal.addEventListener("abort", stop, { once: true });
    });
  }

  async function requestRun(apiUrl, key, signal, timeoutMs = 120000, onPending = () => {}) {
    getScenario(key);
    const controller = new AbortController();
    const cancel = () => controller.abort();
    signal?.addEventListener("abort", cancel, { once: true });
    const timer = setTimeout(cancel, timeoutMs);
    try {
      if (signal?.aborted) controller.abort();
      const post = body => window.fetch(apiUrl, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body), signal: controller.signal,
      });
      let response = await post({ scenario: key, create_pr: false });
      let runId;
      while (response.status === 202 || (runId && response.status === 429)) {
        if (response.status === 202) {
          const pending = await response.json();
          if (pending.status !== "pending" || !/^[a-f0-9]{32}$/.test(pending.run_id) ||
              (runId && pending.run_id !== runId)) {
            throw new Error("Unexpected validation job identifier.");
          }
          runId = pending.run_id;
          onPending();
        }
        await waitForPoll(controller.signal);
        response = await post({ run_id: runId });
      }
      if (!response.ok) {
        if (response.status === 429) {
          const body = await response.json().catch(() => ({}));
          if (body.error?.startsWith("Daily validation limit")) throw new Error("Daily validation limit reached. Try after midnight UTC or view a recorded run.");
          throw new Error("The validation service is busy. Try again shortly.");
        }
        throw new Error(`The validation service returned HTTP ${response.status}.`);
      }
      const result = parseBackendRun(await response.json(), key);
      if (runId && result.run_id !== runId) throw new Error("Unexpected validation job identifier.");
      return result;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", cancel);
    }
  }

  window.DriftGuardDemo = { getScenario, pilotUrl, simulatedRun, recordedRun, reviewReport, parseBackendRun, configuredApiUrl, requestRun, previewMode, recordedMode };
})();
