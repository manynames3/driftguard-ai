"use strict";

const core = window.DriftGuardDemo;
const steps = ["triage", "impact", "remediate", "validate", "policy", "pr"];
const select = (attribute) => document.querySelector("[data-" + attribute + "]");
const scenarioButtons = document.querySelectorAll("[data-scenario-key]");
const viewButtons = document.querySelectorAll("[data-view]");
const runButton = select("run-demo");
const results = select("results");
const requestedKey = new URLSearchParams(window.location.search).get("scenario");
const decisionOnly = () => ["reconcile", "replacement"].includes(selectedKey);
let selectedKey = Object.hasOwn(window.DRIFTGUARD_SCENARIOS, requestedKey) ? requestedKey : "s3";
let activeRun = null;
let sequence = 0;
let runResult = null;
let activeView = "impact";
let copyText = "";
let apiUrl = "";
let configError = "";

try {
  apiUrl = core.configuredApiUrl();
} catch (error) {
  configError = error.message;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function stepState(name, state, label) {
  const step = document.querySelector('[data-step="' + name + '"]');
  step.dataset.state = state;
  step.querySelector("small").textContent = label;
}

function updateMode(simulated = false, failed = false, recorded = !apiUrl) {
  if (recorded && !simulated) {
    select("mode-banner").dataset.state = "recorded";
    select("mode-label").textContent = configError ? "API configuration error" : "Recorded dry runs";
    select("backend-status").textContent = configError ||
      "Local dry runs with fixed inputs. Opening a recording runs nothing and sends no event data.";
    return;
  }
  select("mode-banner").dataset.state = simulated ? "simulation" : "backend";
  select("mode-label").textContent = simulated ? "Browser simulation" : decisionOnly() ? "Live plan review" : "Live Terraform validation";
  select("backend-status").textContent = failed
    ? "The service did not return usable evidence. Retry or view a recording."
    : simulated
      ? "Terraform and policy checks are simulated. No scenario data is submitted to a backend."
      : decisionOnly() ? "Lambda checks a synthetic plan against an approved baseline. No Terraform command, model call or GitHub write."
      : "AWS Lambda runs terraform validate on a fixed example. Only the scenario, dry-run flag and run ID are sent. No live model call or GitHub write.";
}

function renderScenario() {
  const scenario = core.getScenario(selectedKey);
  const detail = scenario.aws_event.detail;
  select("scenario-title").textContent = scenario.title;
  select("scenario-description").textContent = scenario.description;
  select("resource").textContent = detail.resource_type + " / " + detail.resource_id;
  select("severity").textContent = scenario.severity + " / " + scenario.triage_category;
  select("severity").dataset.severity = scenario.severity;
  select("expected").textContent = Object.entries(detail.expected).map(([key, value]) => key + " = " + String(value)).join("\n");
  select("actual").textContent = Object.entries(detail.actual).map(([key, value]) => key + " = " + String(value)).join("\n");
  select("event-json").textContent = JSON.stringify({ issue_description: scenario.issue_description, aws_event: scenario.aws_event, plan: scenario.plan }, null, 2);
  scenarioButtons.forEach((button) => {
    const selected = button.dataset.scenarioKey === selectedKey;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-pressed", String(selected));
  });
  select("pilot-link").href = core.pilotUrl(selectedKey);
}

function resetDemo() {
  sequence += 1;
  activeRun?.abort();
  activeRun = null;
  runResult = null;
  activeView = "impact";
  results.setAttribute("aria-busy", "false");
  runButton.disabled = false;
  select("recorded").hidden = !apiUrl;
  select("recorded").disabled = false;
  runButton.textContent = !apiUrl ? "Review recorded run" : decisionOnly() ? "Review live plan" : "Run real validation";
  select("empty").hidden = false;
  select("error").hidden = true;
  select("error").replaceChildren();
  select("result-content").hidden = true;
  select("result-mode").textContent = "Not run yet";
  delete select("result-mode").dataset.state;
  select("run-status").textContent = "Choose a scenario, then inspect its reviewer package.";
  select("copy-evidence").disabled = false;
  scenarioButtons.forEach((button) => { button.disabled = false; });
  steps.forEach((name) => stepState(name, "idle", "Waiting"));
  updateMode();
  renderScenario();
}

function showCode(text) {
  const pre = element("pre");
  pre.append(element("code", text));
  return pre;
}

function renderView() {
  if (!runResult) return;
  const body = select("evidence-body");
  const simulated = runResult.mode === core.previewMode;
  const recorded = runResult.mode === core.recordedMode;
  const nodes = [];
  const skip = runResult.status === "decision_only";
  const patch = runResult.decision?.patch;
  viewButtons.forEach((button) => {
    const view = button.dataset.view;
    button.hidden = skip && view !== "impact";
    if (view === "impact") button.textContent = skip ? "Decision" : "Impact";
    if (view === "terraform") button.textContent = patch ? "Patch" : "Terraform";
    button.setAttribute("aria-pressed", String(view === activeView));
  });
  if (skip) {
    const plan = JSON.stringify(core.getScenario(selectedKey).plan.resource_changes[0], null, 2);
    nodes.push(element("h3", runResult.decision.reason), showCode(plan));
    copyText = runResult.decision.reason + "\n\n" + plan;
  } else if (activeView === "impact") {
    nodes.push(element("h3", runResult.triage?.severity + " " + runResult.triage?.category + " drift"));
    nodes.push(element("p", runResult.triage?.reason || "No triage explanation returned."));
    const list = element("ul", undefined, "impact-list");
    String(runResult.impact_summary || "").split("\n").filter(Boolean).forEach((line) => {
      list.append(element("li", line.replace(/^- /, "").replaceAll("**", "")));
    });
    nodes.push(list, element("p", core.getScenario(selectedKey).reason_for_fix));
    nodes.push(element("p", "Cost context is an estimate, not a billing calculation.", "evidence-note"));
    copyText = String(runResult.impact_summary || "");
  } else if (activeView === "terraform" && patch) {
    nodes.push(element("h3", "Corrected patch / main.tf"), showCode(patch));
    const file = element("details", undefined, "init-log");
    file.append(element("summary", "Validated file"), showCode(runResult.terraform.hcl));
    nodes.push(file);
    copyText = patch;
  } else if (activeView === "terraform") {
    nodes.push(element("h3", "Proposed Terraform / standalone fixture"));
    nodes.push(element("p", "This is proposed HCL, not a repository-aware patch. Match existing resource addresses and state before using it.", "evidence-note"));
    copyText = runResult.terraform.hcl;
    nodes.push(showCode(copyText));
  } else if (activeView === "validation") {
    const failure = runResult.decision?.failed_checks?.[0];
    if (failure) {
      nodes.push(element("h3", "Attempt 1 / Terraform rejected the draft"), showCode(failure),
        element("h3", "Attempt 2 / Baseline literals restored"));
    }
    nodes.push(element("h3", simulated ? "Simulated validation evidence" : recorded ? "Recorded Terraform output" : "Terraform command evidence"));
    const terraform = runResult.terraform;
    copyText = terraform.validation_output || [terraform.validation_errors, terraform.init_stderr, terraform.validate_stderr].filter(Boolean).join("\n\n");
    if (recorded) copyText = runResult.source + "\n\n" + copyText;
    if (!copyText) copyText = "No Terraform output was returned. Treat this as missing evidence.";
    const validateStart = copyText.indexOf("$ terraform validate ");
    if (validateStart > 0) {
      const initLog = element("details", undefined, "init-log");
      initLog.append(element("summary", recorded ? "Full initialization log" : "Provider initialization"), showCode(copyText.slice(0, validateStart).trim()));
      nodes.push(showCode(copyText.slice(validateStart)), initLog);
    } else {
      nodes.push(showCode(copyText));
    }
    nodes.push(element("h3", simulated ? "Simulated policy result" : "Built-in policy result"));
    const policy = [runResult.policy.output, runResult.policy.errors].filter(Boolean).join("\n\n") || "No policy output returned.";
    nodes.push(showCode(policy), element("p", "Configuration validity does not establish deployment safety. A plan and your policy review are still required.", "evidence-note"));
    copyText += "\n\n" + policy;
    if (failure) copyText = failure + "\n\n" + copyText;
  } else {
    nodes.push(element("h3", simulated ? "Simulated PR body / not submitted" : "PR body / dry run"));
    copyText = runResult.pull_request.preview_body || "";
    if (copyText) nodes.push(showCode(copyText));
    else nodes.push(element("p", runResult.pull_request.error || "PR preparation is blocked or no preview was returned."));
  }
  body.replaceChildren(...nodes);
  select("copy-evidence").disabled = !copyText;
  select("copy-evidence").textContent = activeView === "terraform" ? (patch ? "Copy diff" : "Copy HCL") : "Copy evidence";
}

function finishRun(payload) {
  runResult = payload;
  const simulated = payload.mode === core.previewMode;
  const recorded = payload.mode === core.recordedMode;
  const checksPassed = !simulated && payload.status !== "blocked" && payload.terraform.is_valid && payload.policy.is_compliant;
  const previewReady = Boolean(payload.pull_request.preview_body);
  const skip = payload.status === "decision_only";
  select("download").hidden = !previewReady && !skip;
  const detail = core.getScenario(selectedKey).aws_event.detail;
  const changes = select("changes");
  changes.hidden = skip;
  changes.replaceChildren();
  for (const [field, value] of Object.entries(detail.expected)) {
    if (value === detail.actual[field]) continue;
    const row = element("div");
    row.append(element("code", field), element("del", String(detail.actual[field])),
      element("span", "→"), element("ins", String(value)));
    changes.append(row);
  }
  select("review-note").textContent = {
    s3: "Check bucket policies, ACLs and account-level controls. Confirm whether any public access is intentional.",
    "security-group": "Verify the approved source range and alternate admin access. Match the existing security group in state.",
    rds: "Check peak load, memory and maintenance windows. This standalone example is not a production rollback.",
    correction: "Confirm all four public access settings against bucket policy and the approved baseline.",
    reconcile: "Confirm the plan still matches the approved controls. Do not add another resource.",
    replacement: "Identify what forces replacement. Verify backups and obtain the database owner's approval.",
  }[selectedKey] + " Review the Terraform plan in your own CI.";
  ["triage", "impact", "remediate"].forEach((step) => stepState(step, "done", simulated ? "Example" : recorded ? "Recorded" : "Returned"));
  stepState("validate", simulated ? "simulated" : payload.terraform.is_valid ? "done" : "blocked", simulated ? "Simulated" : payload.terraform.is_valid ? "Passed" : "Blocked");
  stepState("policy", simulated ? "simulated" : payload.policy.is_compliant ? "done" : "blocked", simulated ? "Simulated" : payload.policy.is_compliant ? "Passed" : "Blocked");
  stepState("pr", simulated ? "simulated" : checksPassed && previewReady ? "done" : "blocked", simulated ? "Example" : checksPassed && previewReady ? "Preview ready" : "Blocked");
  select("result-mode").textContent = recorded ? payload.source : simulated ? "Simulated example" :
    "Live run / " + payload.run_id + (Number.isFinite(payload.duration_ms) ? " / " + (payload.duration_ms / 1000).toFixed(2) + " s" : "");
  select("result-mode").dataset.state = simulated ? "simulation" : checksPassed ? "success" : "blocked";
  select("result-summary").textContent = recorded
    ? "Terraform and built-in checks passed on this fixture. No PR was opened. Observed values → proposed baseline:"
    : simulated
    ? "Fixed scenario output. Terraform and policy checks were not executed. No GitHub PR was created."
    : checksPassed && previewReady
      ? "Terraform and built-in policy checks passed. A dry-run PR preview was prepared; deployment safety still needs review."
      : "The backend did not produce a review-ready PR. Inspect check errors and missing evidence below.";
  if (!simulated && !checksPassed) activeView = "validation";
  select("run-status").textContent = recorded ? "Recorded dry run ready." : simulated ? "Simulated reviewer package ready." : checksPassed && previewReady ? "Validation evidence and PR preview ready." : "PR preparation blocked.";
  if (skip) {
    activeView = "impact";
    const stop = payload.decision.strategy === "block";
    const title = stop ? "Replacement blocked." : "No code change needed.";
    select("result-mode").dataset.state = stop ? "blocked" : "recorded";
    select("result-summary").textContent = title + " Terraform validation and policy checks skipped. No PR prepared.";
    select("run-status").textContent = title;
    for (const name of ["impact", "remediate", "validate", "policy"]) stepState(name, "idle", "Skipped");
    stepState("pr", stop ? "blocked" : "idle", stop ? "Blocked" : "Not needed");
  } else if (checksPassed && payload.decision?.patch) {
    activeView = "terraform";
    select("result-summary").textContent = "First draft rejected. The corrected patch passed Terraform and policy checks. Open Validation to inspect both attempts.";
    stepState("validate", "done", "Retry passed");
  }
  select("result-content").hidden = false;
  select("empty").hidden = true;
  renderView();
}

async function runDemo(forceSimulation = false, recorded = !apiUrl) {
  resetDemo();
  const thisSequence = sequence;
  const controller = new AbortController();
  activeRun = controller;
  runButton.disabled = true;
  select("recorded").disabled = true;
  scenarioButtons.forEach((button) => { button.disabled = true; });
  results.setAttribute("aria-busy", "true");
  select("empty").hidden = true;
  steps.forEach((step) => stepState(step, "running", "Pending"));
  const simulated = forceSimulation;
  updateMode(simulated, false, recorded);
  const started = Date.now();
  select("run-status").textContent = simulated || recorded ? "Loading example..." : "Starting live review...";
  const showPending = () => {
    if (thisSequence !== sequence) return;
    const elapsed = Math.round((Date.now() - started) / 1000);
    select("run-status").textContent = "Review in progress (" + elapsed + " s). The first run can take up to two minutes.";
  };
  try {
    const payload = simulated ? core.simulatedRun(selectedKey) : recorded ?
      core.recordedRun(selectedKey) : await core.requestRun(apiUrl, selectedKey, controller.signal, 120000, showPending);
    if (thisSequence !== sequence) return;
    finishRun(payload);
  } catch (error) {
    if (thisSequence !== sequence) return;
    steps.forEach((step) => stepState(step, "blocked", "No evidence"));
    updateMode(false, true);
    const errorBox = select("error");
    errorBox.hidden = false;
    errorBox.append(element("h3", recorded ? "Recording unavailable" : "Real validation unavailable"));
    errorBox.append(element("p", error.name === "AbortError" ? "No validation result was received within two minutes." : error.message));
    if (!recorded) {
      const replay = element("button", "View recorded run", "button primary");
      replay.type = "button";
      replay.addEventListener("click", () => runDemo(false, true));
      errorBox.append(replay);
    }
    if (!core.getScenario(selectedKey).plan) {
      const simulationButton = element("button", "View simulated example", "button secondary");
      simulationButton.type = "button";
      simulationButton.addEventListener("click", () => runDemo(true));
      errorBox.append(simulationButton);
    }
    select("result-mode").textContent = "No validation evidence";
    select("run-status").textContent = "Evidence unavailable. Retry the review.";
  } finally {
    if (thisSequence === sequence) {
      activeRun = null;
      runButton.disabled = false;
      select("recorded").disabled = false;
      scenarioButtons.forEach((button) => { button.disabled = false; });
      results.setAttribute("aria-busy", "false");
      results.focus({ preventScroll: true });
      results.scrollIntoView({ block: "start" });
    }
  }
}

scenarioButtons.forEach((button) => button.addEventListener("click", () => {
  selectedKey = button.dataset.scenarioKey;
  const url = new URL(window.location.href);
  url.searchParams.set("scenario", selectedKey);
  window.history.replaceState(null, "", url);
  resetDemo();
}));
viewButtons.forEach((button) => button.addEventListener("click", () => {
  activeView = button.dataset.view;
  renderView();
}));
runButton.addEventListener("click", () => runDemo());
select("recorded").addEventListener("click", () => runDemo(false, true));
select("reset-demo").addEventListener("click", resetDemo);
select("download").addEventListener("click", () => {
  if (!runResult?.pull_request.preview_body && runResult?.status !== "decision_only") return;
  const url = URL.createObjectURL(new Blob([core.reviewReport(runResult)], { type: "text/markdown;charset=utf-8" }));
  const link = element("a");
  link.href = url;
  link.download = "driftguard-" + selectedKey + "-review.md";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
select("copy-evidence").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(copyText);
    select("copy-evidence").textContent = "Copied";
    select("run-status").textContent = "Evidence copied.";
  } catch {
    select("copy-evidence").textContent = "Select text manually";
    select("run-status").textContent = "Clipboard unavailable. The evidence remains visible for selection.";
  }
});
resetDemo();
