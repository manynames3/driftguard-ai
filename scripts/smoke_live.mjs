/* Explicit opt-in: consumes three public dry runs, never creates a PR. */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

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
  for (const scenario of ["s3", "security-group", "rds"]) {
    const mobile = scenario === "rds";
    await page.setViewportSize(mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 });
    await page.goto(origin + "/demo.html?scenario=" + scenario);
    await page.getByRole("button", { name: "View recording" }).click();
    assert.match(await page.locator("[data-result-mode]").innerText(), /Recorded local/);
    const apiResponse = r => r.request().method() === "POST" && r.url().endsWith("/api/demo/run");
    const pending = page.waitForResponse(apiResponse, { timeout: 40000 });
    await page.getByRole("button", { name: "Run real validation" }).click();
    const initial = await pending;
    assert.deepEqual(initial.request().postDataJSON(), { scenario, create_pr: false });
    assert.equal(initial.status(), 202);
    const job = await initial.json();
    const response = await page.waitForResponse(r => apiResponse(r) && r.status() === 200, { timeout: 120000 });
    assert.deepEqual(response.request().postDataJSON(), { run_id: job.run_id });
    assert.equal(response.status(), 200);
    const result = await response.json();
    assert.equal(result.run_id, job.run_id);
    assert.equal(result.status, "dry_run_ready", result.terraform?.validation_errors);
    assert.equal(result.pull_request.created, false);
    assert.equal(result.policy.is_compliant, true);
    assert.equal(result.terraform.is_valid, true);
    assert.equal(result.run_history_warning, undefined);
    await page.locator("[data-result-content]").waitFor({ state: "visible" });
    assert.ok((await page.locator("[data-result-mode]").innerText()).includes(result.run_id));
    await page.locator("[data-view=validation]").click();
    assert.match(await page.locator("[data-evidence-body]").innerText(), /Success! The configuration is valid/);
    await page.locator("[data-view=pr]").click();
    assert.ok((await page.locator("[data-evidence-body]").innerText()).includes("DriftGuard AI Remediation"));
    const pendingDownload = page.waitForEvent("download");
    await page.locator("[data-download]").click();
    const report = await readFile(await (await pendingDownload).path(), "utf8");
    assert.ok(report.includes(result.run_id) && report.includes(result.terraform.hcl));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    console.log(scenario, result.status, result.duration_ms, "ms");
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
