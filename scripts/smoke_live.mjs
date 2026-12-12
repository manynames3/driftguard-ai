/* Explicit opt-in: consumes six public dry runs, never creates a PR. */
import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";

const { chromium } = await import(process.env.DRIFTGUARD_PLAYWRIGHT_MODULE || "playwright");
const origin = process.env.DRIFTGUARD_PREVIEW_URL || "https://driftguard-ai.pages.dev";
const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", msg => { if (msg.type() === "error") errors.push(msg.text()); });
  const home = await page.goto(origin);
  assert.equal(home.status(), 200);
  assert.ok(await page.locator(".product-screenshot img").evaluate(img => img.naturalWidth > 0));
  const measurements = [];
  const cases = {s3: "draft", "security-group": "draft", rds: "draft", reconcile: "reconcile", correction: "patch", replacement: "block"};
  for (const [scenario, strategy] of Object.entries(cases)) {
    const skip = ["reconcile", "block"].includes(strategy);
    const mobile = ["rds", "correction", "replacement"].includes(scenario);
    await page.setViewportSize(mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 });
    await page.goto(origin + "/demo.html?scenario=" + scenario);
    await page.getByRole("button", { name: "View recording" }).click();
    assert.match(await page.locator("[data-result-mode]").innerText(), /Recorded local/);
    const apiResponse = r => r.request().method() === "POST" && r.url().endsWith("/api/demo/run");
    const pending = page.waitForResponse(apiResponse, { timeout: 40000 });
    const started = performance.now();
    await page.locator("[data-run-demo]").click();
    const initial = await pending;
    assert.deepEqual(initial.request().postDataJSON(), { scenario, create_pr: false });
    assert.equal(initial.status(), 202);
    const job = await initial.json();
    const response = await page.waitForResponse(r => apiResponse(r) && r.status() === 200, { timeout: 120000 });
    assert.deepEqual(response.request().postDataJSON(), { run_id: job.run_id });
    assert.equal(response.status(), 200);
    const result = await response.json();
    assert.equal(result.run_id, job.run_id);
    assert.equal(result.status, skip ? "decision_only" : "dry_run_ready", result.terraform?.validation_errors);
    assert.equal(result.decision.strategy, strategy);
    assert.equal(result.safety.auto_apply, false);
    assert.ok(Number.isFinite(result.duration_ms));
    assert.equal(result.pull_request.created, false);
    assert.equal(result.policy.is_compliant, !skip);
    assert.equal(result.terraform.is_valid, !skip);
    assert.equal(result.run_history_warning, undefined);
    await page.locator("[data-result-content]").waitFor({ state: "visible" });
    assert.ok((await page.locator("[data-result-mode]").innerText()).includes(result.run_id));
    measurements.push({scenario, strategy, worker_ms: result.duration_ms,
      browser_ms: Math.round(performance.now() - started), validation: skip ? "skipped" : "passed",
      failed_attempts: result.decision.failed_checks.length, pr_created: result.pull_request.created});
    if (skip) {
      assert.equal(result.terraform.hcl + result.terraform.validation_output + result.pull_request.preview_body, "");
      assert.equal(await page.locator("[data-view=pr]").isVisible(), false);
      assert.match(await page.locator("[data-result-summary]").innerText(), /skipped/);
    } else {
      if (strategy === "patch") assert.match(await page.locator("[data-evidence-body]").innerText(), /--- a\/main.tf/);
      await page.locator("[data-view=validation]").click();
      const evidence = await page.locator("[data-evidence-body]").innerText();
      assert.match(evidence, /Success! The configuration is valid/);
      if (strategy === "patch") assert.match(evidence, /missing_control/);
      await page.locator("[data-view=pr]").click();
      assert.ok((await page.locator("[data-evidence-body]").innerText()).includes("DriftGuard AI Remediation"));
    }
    const pendingDownload = page.waitForEvent("download");
    await page.locator("[data-download]").click();
    const report = await readFile(await (await pendingDownload).path(), "utf8");
    assert.ok(report.includes(result.run_id) && report.includes(result.terraform.hcl));
    if (skip) assert.ok(report.includes(result.decision.reason) && !report.includes("## PR preview"));
    if (strategy === "patch") assert.ok(report.includes(result.decision.patch) && report.includes("missing_control"));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    console.log(scenario, result.status, result.duration_ms, "ms");
  }
  assert.deepEqual(errors, []);
  if (process.env.DRIFTGUARD_RECORD_METRICS === "1") {
    const snapshot = { measured_at: new Date().toISOString(), measurements };
    await writeFile(new URL("../site/operational-results.json", import.meta.url), JSON.stringify(snapshot, null, 2) + "\n");
  }
} finally {
  await browser.close();
}
