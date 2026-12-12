"use strict";

// GitHub owns submission and issue receipts; this page does not pretend signup is live.
document.querySelectorAll("[data-pilot-link]").forEach((link) => {
  link.href = window.DriftGuardDemo.pilotUrl();
});

// Static release artifacts only. Loading the homepage never starts an AWS job.
async function showResults() {
  if (location.protocol === "file:") return;
  const [runs, model] = await Promise.all(["operational-results", "model-evaluation"].map(async name => {
    const response = await fetch("./" + name + ".json");
    if (!response.ok) throw new Error("Evidence unavailable");
    return response.json();
  }));
  const times = runs.measurements.map(row => row.browser_ms / 1000);
  const passed = runs.measurements.filter(row => row.validation === "passed").length;
  document.querySelector("[data-operations]").textContent =
    runs.measured_at.slice(0, 10) + ": " + passed + " validated proposals, " + (times.length - passed) +
    " decisions without a PR. Browser wait: " + Math.min(...times).toFixed(1) + " to " +
    Math.max(...times).toFixed(1) + " seconds. A single sample, not a speed guarantee.";
  document.querySelector("[data-evaluation]").textContent =
    "Qwen3-1.7B matched " + model.correct + " of " + model.total + " labels exactly, and " +
    model.choice_correct + " of " + model.total + " when limited to six choices. Plan decisions use rules, not this model.";
}

showResults().catch(() => {
  // Keep the static descriptions and direct artifact links available offline.
});
