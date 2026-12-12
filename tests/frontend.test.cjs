const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

function load(fetch = async () => { throw new Error("Unexpected network request"); }) {
  const context = vm.createContext({ window: { fetch }, URL, AbortController, DOMException, setTimeout, clearTimeout });
  for (const file of ["scenarios.js", "recordings.js", "demo-core.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../site", file), "utf8"), context);
  }
  return { core: context.window.DriftGuardDemo, window: context.window };
}

function backendPayload(key = "s3") {
  return {
    mode: "lambda-real-terraform-validate", run_id: "test-run", status: "dry_run_ready",
    scenario: { key }, triage: { category: "security", severity: "high", reason: "Fixture" },
    impact_summary: "Fixture", terraform: { is_valid: true, hcl: load().core.getScenario(key).terraform_hcl.trim(), validation_output: "Success" },
    policy: { is_compliant: true, output: "Checked" },
    pull_request: { preview_body: "PR", url: "", created: false },
  };
}

test("recordings bind the validated HCL, dry run transcript, report and fixture", () => {
  const { core, window } = load();
  for (const key of Object.keys(window.DRIFTGUARD_SCENARIOS)) {
    const run = core.recordedRun(key);
    if (["reconcile", "replacement"].includes(key)) {
      assert.equal(run.status, "decision_only");
      assert.match(core.reviewReport(run), /checks skipped/);
      assert.doesNotMatch(core.reviewReport(run), /PR preview/);
      const live = { ...backendPayload(key), ...run, mode: "lambda-real-terraform-validate" };
      assert.equal(core.parseBackendRun(live, key).status, "decision_only");
      live.terraform.is_valid = true;
      assert.throws(() => core.parseBackendRun(live, key), /Unexpected Terraform/);
      continue;
    }
    if (key === "correction") {
      assert.match(core.reviewReport(run), /missing_control/);
      assert.match(core.reviewReport(run), /--- a\/main.tf/);
      assert.throws(() => core.parseBackendRun(backendPayload(key), key), /Decision evidence/);
    }
    assert.equal(run.sha256, require("node:crypto").createHash("sha256").update(run.terraform.hcl).digest("hex"));
    const report = core.reviewReport(run);
    assert.ok(report.includes(run.terraform.hcl));
    assert.match(report, /Recorded local dry run/);
    assert.match(report, /terraform validate -no-color\nexit_code=0/);
    assert.match(report, /No PR created/);
    assert.doesNotMatch(report, /\/Users\/|\/private\/|\/Volumes\/|\/tmp\//);
    window.DRIFTGUARD_RECORDINGS.scenarios[key].hcl = "terraform {}";
    assert.throws(() => core.recordedRun(key), /does not match/);
  }
});

test("dry runs reject wrong HCL, missing logs and writes; blocked status takes precedence", () => {
  const { core } = load();
  const payload = backendPayload();
  for (const patch of [{ hcl: "terraform {}" }, { validation_output: " " }]) {
    assert.throws(() => core.parseBackendRun({ ...payload, terraform: { ...payload.terraform, ...patch } }, "s3"));
  }
  const blocked = core.parseBackendRun({ ...payload, status: "blocked" }, "s3");
  assert.equal(blocked.pull_request.preview_body, "");
  payload.pull_request.created = true;
  assert.throws(() => core.parseBackendRun(payload, "s3"), /unexpected PR/);
});

test("all three browser fixtures explicitly label checks and copied PRs as simulated", () => {
  const { core } = load();
  for (const key of ["s3", "security-group", "rds"]) {
    const run = core.simulatedRun(key);
    assert.equal(run.terraform.is_valid, null);
    assert.equal(run.policy.is_compliant, null);
    assert.match(run.terraform.validation_output, /Terraform was not executed/);
    assert.match(run.pull_request.preview_body, /simulated PR preview/);
    assert.equal(run.pull_request.created, false);
    assert.ok(run.terraform.hcl.includes("resource"));
  }
});

test("scenario lookup rejects unknown keys and inherited properties", () => {
  const { core } = load();
  assert.throws(() => core.getScenario("toString"), /Unknown/);
  assert.throws(() => core.getScenario("iam"), /Unknown/);
});

test("blocked real checks cannot become a ready PR even with inconsistent backend output", () => {
  const { core } = load();
  for (const field of ["terraform", "policy"]) {
    const payload = backendPayload();
    payload[field][field === "terraform" ? "is_valid" : "is_compliant"] = false;
    const run = core.parseBackendRun(payload, "s3");
    assert.equal(run.status, "blocked");
    assert.equal(run.pull_request.preview_body, "");
    assert.equal(payload.pull_request.preview_body, "PR");
  }
});

test("rejects mismatched, incomplete and unsafe backend results", () => {
  const { core } = load();
  assert.throws(() => core.parseBackendRun({}, "s3"), /incomplete/);
  assert.throws(() => core.parseBackendRun(backendPayload("rds"), "s3"), /incomplete/);
  assert.throws(() => core.parseBackendRun({ ...backendPayload(), triage: {} }, "s3"), /incomplete/);
  const payload = backendPayload();
  payload.pull_request.url = "javascript:alert(1)";
  assert.throws(() => core.parseBackendRun(payload, "s3"), /unexpected PR link/);
});

test("public requests send only a fixed scenario and explicitly disable PR creation", async () => {
  const { core } = load(async (url, options) => {
    assert.equal(url, "https://example.com/api/demo/run");
    assert.deepEqual(JSON.parse(options.body), { scenario: "s3", create_pr: false });
    assert.equal(options.headers["Content-Type"], "application/json");
    return { ok: true, json: async () => backendPayload() };
  });
  const run = await core.requestRun("https://example.com/api/demo/run", "s3");
  assert.equal(run.terraform.is_valid, true);
});

test("busy and network failures stay errors instead of silently switching to simulation", async () => {
  const busy = load(async () => new Response("Busy", { status: 429 })).core;
  await assert.rejects(busy.requestRun("https://example.com", "s3"), /busy/);
  const daily = load(async () => new Response('{"error":"Daily validation limit reached"}', { status: 429 })).core;
  await assert.rejects(daily.requestRun("https://example.com", "s3"), /midnight UTC/);
  const failed = load(async () => { throw new Error("Network failed"); }).core;
  await assert.rejects(failed.requestRun("https://example.com", "s3"), /Network failed/);
});

test("async validation polls by job ID, never resubmits a scenario", async () => {
  const run_id = "1".repeat(32);
  const calls = [];
  const { core } = load(async (_, options) => {
    calls.push(JSON.parse(options.body));
    return calls.length === 1
      ? Response.json({ status: "pending", run_id }, { status: 202 })
      : Response.json({ ...backendPayload(), run_id });
  });
  const result = await core.requestRun("https://example.com", "s3");
  assert.equal(result.run_id, run_id);
  assert.deepEqual(calls, [{ scenario: "s3", create_pr: false }, { run_id }]);
});

test("reset cancels a pending job poll before a second request", async () => {
  const controller = new AbortController();
  let count = 0;
  const { core } = load(async () => {
    count++;
    return Response.json({ status: "pending", run_id: "a".repeat(32) }, { status: 202 });
  });
  await assert.rejects(core.requestRun("https://example.com", "s3", controller.signal, 5000,
    () => controller.abort()), { name: "AbortError" });
  assert.equal(count, 1);
});

test("requests abort on timeout and explicit cancellation", async () => {
  const { core } = load((url, { signal }) => new Promise((resolve, reject) => {
    const abort = () => reject(new DOMException("Aborted", "AbortError"));
    if (signal.aborted) return abort();
    signal.addEventListener("abort", abort, { once: true });
  }));
  await assert.rejects(core.requestRun("https://example.com", "s3", undefined, 5), { name: "AbortError" });
  const controller = new AbortController();
  const pending = core.requestRun("https://example.com", "s3", controller.signal);
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
});

test("API config ignores local storage and permits HTTPS or explicit localhost only", () => {
  const { core, window } = load();
  assert.equal(core.configuredApiUrl(), "");
  window.DRIFTGUARD_DEMO_API_URL = "http://example.com/api";
  assert.throws(() => core.configuredApiUrl(), /HTTPS/);
  window.DRIFTGUARD_DEMO_API_URL = "http://127.0.0.1:4176/api";
  assert.equal(core.configuredApiUrl(), "http://127.0.0.1:4176/api");
});

test("pilot inquiry opens the existing GitHub issue composer with a public-data warning", () => {
  const { core } = load();
  const url = new URL(core.pilotUrl("rds"));
  assert.equal(url.origin, "https://github.com");
  assert.equal(url.pathname, "/manynames3/driftguard-ai/issues/new");
  assert.match(url.searchParams.get("title"), /RDS/);
  assert.match(url.searchParams.get("body"), /Do not include credentials/);
});
