const ROLE_IDS = ["supervisor", "context", "code_generator", "reviewer", "tester"];
const state = { run: null, pollTimer: null, providers: new Map(), roleDefaults: {} };
const RUN_STORAGE_KEY = "ai-workbench-run-id";
const byId = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const headers = { ...options.headers };
  if (options.body && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch(path, { ...options, headers });
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json() : null;
  if (!response.ok) {
    const error = new Error(payload?.detail || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

function reportError(error) {
  byId("feedback").textContent = error.message || "Something went wrong. Please try again.";
  byId("feedback").hidden = false;
  byId("notice").hidden = true;
}

function reportNotice(message) {
  byId("notice").textContent = message;
  byId("notice").hidden = false;
  byId("feedback").hidden = true;
}

function clearMessages() {
  byId("feedback").hidden = true;
  byId("notice").hidden = true;
}

function setBusy(button, busy, busyText) {
  if (busy) {
    button.dataset.originalText = button.textContent;
    button.textContent = busyText;
  } else if (button.dataset.originalText) {
    button.textContent = button.dataset.originalText;
    delete button.dataset.originalText;
  }
  button.disabled = busy;
}

function addTextItem(list, text) {
  const item = document.createElement("li");
  item.textContent = text;
  list.append(item);
}

async function loadAIStatus() {
  const badge = byId("ai-status");
  try {
    const status = await api("/api/ai/status");
    badge.textContent = status.message;
    badge.className = `status ${status.model_available ? "ready" : "offline"}`;
    badge.title = `Model: ${status.model} · ${status.url}`;
  } catch (error) {
    badge.textContent = error.message;
    badge.className = "status offline";
  }
}

function selectedRoles() {
  return Object.fromEntries(ROLE_IDS.map((role) => [
    role,
    {
      provider: byId(`provider-${role}`).value,
      model: byId(`model-${role}`).value.trim(),
      fallback_to_ollama: byId(`fallback-${role}`).checked,
    },
  ]));
}

function updateRoleStatus(role) {
  const provider = state.providers.get(byId(`provider-${role}`).value);
  const status = byId(`provider-status-${role}`);
  if (!provider) {
    status.textContent = "Provider status unavailable.";
    return;
  }
  status.textContent = provider.available
    ? provider.status
    : `${provider.status} · unavailable: ${provider.message}`;
}

function updateCloudNotice() {
  const hasCloudRole = Object.values(selectedRoles()).some((settings) => settings.provider !== "ollama");
  byId("cloud-data-notice").hidden = !hasCloudRole;
  if (!hasCloudRole) byId("acknowledge-cloud").checked = false;
}

function applyRoleDefaults() {
  for (const role of ROLE_IDS) {
    const settings = state.roleDefaults[role];
    if (!settings) continue;
    byId(`provider-${role}`).value = settings.provider;
    byId(`model-${role}`).value = settings.model;
    byId(`fallback-${role}`).checked = settings.fallback_to_ollama;
    updateRoleStatus(role);
  }
  updateCloudNotice();
}

async function loadAIProviders() {
  try {
    const result = await api("/api/ai/providers");
    state.providers = new Map(result.providers.map((provider) => [provider.id, provider]));
    state.roleDefaults = result.roles;
    const selectors = [
      byId("same-provider"),
      ...ROLE_IDS.map((role) => byId(`provider-${role}`)),
    ];
    for (const selector of selectors) {
      selector.replaceChildren();
      for (const provider of result.providers) {
        const option = document.createElement("option");
        option.value = provider.id;
        option.textContent = `${provider.label} · ${provider.status}`;
        option.disabled = !provider.available;
        selector.append(option);
      }
    }
    applyRoleDefaults();
  } catch (error) {
    reportError(error);
  }
}

function renderPlan(plan) {
  byId("plan-summary").value = plan.summary;
  byId("plan-target").value = plan.deployment_target;
  for (const [id, values] of [
    ["plan-requirements", plan.requirements],
    ["plan-assumptions", plan.assumptions],
    ["plan-questions", plan.questions],
  ]) {
    const list = byId(id);
    list.replaceChildren();
    if (!values.length) addTextItem(list, "None identified.");
    else values.forEach((value) => addTextItem(list, value));
  }
  byId("question-acknowledgement").hidden = plan.questions.length === 0;
  byId("acknowledge-questions").checked = false;
  renderTasks();
  byId("plan-panel").hidden = false;
}

function renderTasks() {
  const list = byId("plan-tasks");
  list.replaceChildren();
  state.run.plan.tasks.forEach((task, index) => {
    const item = document.createElement("li");
    item.className = "plan-task";
    const heading = document.createElement("label");
    heading.className = "field";
    heading.textContent = `Task ${index + 1} · title`;
    const title = document.createElement("input");
    title.value = task.title;
    title.maxLength = 200;
    title.required = true;
    title.addEventListener("input", () => { task.title = title.value; });
    heading.append(title);
    const descriptionLabel = document.createElement("label");
    descriptionLabel.className = "field";
    descriptionLabel.textContent = "Implementation detail";
    const description = document.createElement("textarea");
    description.rows = 2;
    description.maxLength = 4000;
    description.required = true;
    description.value = task.description;
    description.addEventListener("input", () => { task.description = description.value; });
    descriptionLabel.append(description);
    const criteriaLabel = document.createElement("label");
    criteriaLabel.className = "field";
    criteriaLabel.textContent = "Acceptance criteria · one per line";
    const criteria = document.createElement("textarea");
    criteria.rows = Math.min(6, Math.max(2, task.acceptance_criteria.length));
    criteria.value = task.acceptance_criteria.join("\n");
    criteria.addEventListener("input", () => {
      task.acceptance_criteria = criteria.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    });
    criteriaLabel.append(criteria);

    const controls = document.createElement("div");
    controls.className = "task-controls";
    for (const [label, targetIndex] of [["Move task up", index - 1], ["Move task down", index + 1]]) {
      const button = document.createElement("button");
      button.className = "icon-button";
      button.type = "button";
      button.textContent = targetIndex < index ? "↑" : "↓";
      button.disabled = targetIndex < 0 || targetIndex >= state.run.plan.tasks.length;
      button.setAttribute("aria-label", label);
      button.addEventListener("click", () => {
        const [moved] = state.run.plan.tasks.splice(index, 1);
        state.run.plan.tasks.splice(targetIndex, 0, moved);
        renderTasks();
      });
      controls.append(button);
    }
    const remove = document.createElement("button");
    remove.className = "icon-button remove-task";
    remove.type = "button";
    remove.textContent = "×";
    remove.disabled = state.run.plan.tasks.length <= 3;
    remove.setAttribute("aria-label", "Remove task");
    remove.addEventListener("click", () => {
      state.run.plan.tasks.splice(index, 1);
      renderTasks();
    });
    controls.append(remove);
    item.append(heading, descriptionLabel, criteriaLabel, controls);
    list.append(item);
  });
}

function renderReview(run) {
  const review = run.review || {};
  byId("review-summary").textContent = review.summary || "Review report unavailable.";
  const findings = byId("review-findings");
  findings.replaceChildren();
  if (!review.findings?.length) addTextItem(findings, "No actionable findings reported.");
  else {
    review.findings.forEach((finding) => {
      const location = finding.path ? ` (${finding.path}${finding.line ? `:${finding.line}` : ""})` : "";
      addTextItem(findings, `${finding.severity.toUpperCase()}${location}: ${finding.finding} Recommendation: ${finding.recommendation}`);
    });
  }
  const testReport = run.test_report || {};
  byId("test-summary").textContent = testReport.summary || "Test report unavailable.";
  const sandboxTests = testReport.sandbox_tests || {};
  byId("sandbox-test-output-panel").hidden = !sandboxTests.output;
  byId("sandbox-test-output").textContent = sandboxTests.output || "";
  const checks = byId("static-checks");
  checks.replaceChildren();
  for (const check of testReport.static_checks || []) addTextItem(checks, `${check.check}: ${check.result}`);
  for (const check of testReport.checks || []) addTextItem(checks, `${check.requirement}: ${check.verification}`);
  byId("download-project").href = `/api/generation/runs/${encodeURIComponent(run.id)}/artifact`;
  byId("result-panel").hidden = false;
}

function renderRunUsage(run) {
  const container = byId("run-usage");
  container.replaceChildren();
  const roles = run.roles || {};
  for (const role of ROLE_IDS) {
    const settings = roles[role] || {};
    const fallback = settings.fallback_used ? " · local Ollama fallback used" : "";
    const line = document.createElement("div");
    line.textContent = `${role.replaceAll("_", " ")}: ${settings.actual_provider || settings.provider || "unknown"} / ${settings.actual_model || settings.model || "unknown"}${fallback}`;
    container.append(line);
  }
  const usage = run.token_usage || {};
  const total = document.createElement("div");
  total.textContent = `Run estimate: ${usage.total_tokens || 0} tokens (${usage.input_tokens || 0} input, ${usage.output_tokens || 0} output).`;
  container.append(total);
  for (const [provider, value] of Object.entries(usage.by_provider || {})) {
    const line = document.createElement("div");
    line.textContent = `This run · ${provider}: ${value.total_tokens} estimated tokens (${value.input_tokens} input, ${value.output_tokens} output).`;
    container.append(line);
  }
  for (const [provider, value] of Object.entries(run.daily_usage || {})) {
    const line = document.createElement("div");
    const cap = value.cap === null || value.cap === undefined ? "cap not configured" : `of ${value.cap} daily tokens`;
    line.textContent = `${provider}: ${value.tokens} estimated tokens today ${cap}; ${value.reserved_tokens || 0} reserved for calls in progress.`;
    container.append(line);
  }
}

function updateRunView(run) {
  state.run = run;
  localStorage.setItem(RUN_STORAGE_KEY, run.id);
  byId("run-heading").textContent = run.plan?.summary?.slice(0, 90) || "Your project";
  byId("run-status").textContent = run.status.replaceAll("_", " ");
  byId("run-ai-provider").textContent = "Provider/model choices are saved per role; token counts are approximate.";
  renderRunUsage(run);
  byId("run-stage").textContent = `${run.stage || ""}${run.checkpoint_hits ? ` Reused ${run.checkpoint_hits} saved steps.` : ""}`;
  const repairs = run.runtime_repair_history || [];
  byId("runtime-repair-panel").hidden = repairs.length === 0;
  const repairList = byId("runtime-repair-list");
  repairList.replaceChildren();
  for (const repair of repairs) {
    const item = document.createElement("li");
    item.textContent = `Attempt ${repair.attempt}: ${repair.category} — ${repair.outcome}; test: ${repair.test_status}; changed: ${(repair.modified_files || []).join(", ") || "none"}. ${repair.error || repair.summary || ""}`;
    if (repair.steps?.length) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = `Repair agent: ${repair.steps.length} step${repair.steps.length === 1 ? "" : "s"}`;
      const steps = document.createElement("ol");
      for (const step of repair.steps) {
        const line = document.createElement("li");
        const command = document.createElement("code");
        command.textContent = step.command;
        const failed = step.exit_code ? ` (exit code ${step.exit_code})` : "";
        line.append(`${step.thought} `, command, failed);
        steps.append(line);
      }
      details.append(summary, steps);
      item.append(details);
    }
    repairList.append(item);
  }

  byId("run-panel").hidden = false;
  const active = run.status === "analyzing" || run.status === "generating";
  byId("cancel-run").hidden = !active;
  byId("retry-run").hidden = !["failed", "cancelled", "interrupted"].includes(run.status);
  byId("resume-run").hidden = !["failed", "cancelled", "interrupted"].includes(run.status);
  byId("delete-run").hidden = active;
  if (run.status === "awaiting_approval" && run.plan) {
    renderPlan(run.plan);
  } else if (run.status === "complete") {
    byId("plan-panel").hidden = true;
    renderReview(run);
  } else if (run.status === "failed") {
    byId("plan-panel").hidden = true;
    byId("result-panel").hidden = true;
    reportError(new Error(run.error || "Generation failed. Check app.log for details."));
    stopPolling();
  } else if (run.status === "cancelled" || run.status === "interrupted") {
    byId("plan-panel").hidden = true;
    byId("result-panel").hidden = true;
    reportNotice(run.status === "cancelled"
      ? "This run was cancelled. You can retry it from its saved inputs."
      : "This run was interrupted by a backend restart. Resume saved progress or retry from the start.");
    stopPolling();
  }
}

function stopPolling() {
  if (state.pollTimer) clearTimeout(state.pollTimer);
  state.pollTimer = null;
}

async function pollRun(runId) {
  try {
    const run = await api(`/api/generation/runs/${encodeURIComponent(runId)}`);
    updateRunView(run);
    if (run.status === "analyzing" || run.status === "generating") {
      state.pollTimer = setTimeout(() => pollRun(runId), 1500);
    } else {
      stopPolling();
      if (run.status === "awaiting_approval") reportNotice("Review the detailed plan and acceptance criteria before approving.");
      if (run.status === "complete") reportNotice(run.verification_status === "verified"
        ? "Verified ZIP is ready. Review the test results before deployment."
        : "UNVERIFIED ZIP is ready: sandbox tests were not run. Do not deploy without testing.");
    }
  } catch (error) {
    reportError(error);
    stopPolling();
  }
}

byId("requirements-files").addEventListener("change", (event) => {
  const files = Array.from(event.currentTarget.files);
  byId("selected-files").textContent = files.length
    ? `${files.length} document${files.length === 1 ? "" : "s"} selected: ${files.map((file) => file.name).join(", ")}`
    : "No requirement documents selected.";
});

for (const role of ROLE_IDS) {
  byId(`provider-${role}`).addEventListener("change", () => {
    updateRoleStatus(role);
    updateCloudNotice();
  });
}
byId("apply-same-provider").addEventListener("click", () => {
  const provider = byId("same-provider").value;
  for (const role of ROLE_IDS) {
    byId(`provider-${role}`).value = provider;
    updateRoleStatus(role);
  }
  updateCloudNotice();
});

byId("generation-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  clearMessages();
  stopPolling();
  const roles = selectedRoles();
  const cloudSelected = Object.values(roles).some((settings) => settings.provider !== "ollama");
  if (cloudSelected && !byId("acknowledge-cloud").checked) {
    reportError(new Error("Acknowledge the cloud data disclosure before starting this run."));
    return;
  }
  const button = byId("start-run");
  setBusy(button, true, "Analyzing requirements…");
  try {
    const data = new FormData();
    for (const file of byId("requirements-files").files) data.append("requirements", file);
    const source = byId("source-zip").files[0];
    if (source) data.append("source_zip", source);
    data.append("deployment_target", byId("deployment-target").value);
    data.append("roles", JSON.stringify(roles));
    data.append("cloud_acknowledged", String(!cloudSelected || byId("acknowledge-cloud").checked));
    const run = await api("/api/generation/runs", { method: "POST", body: data });
    state.run = run;
    byId("upload-panel").hidden = true;
    byId("plan-panel").hidden = true;
    byId("result-panel").hidden = true;
    updateRunView(run);
    state.pollTimer = setTimeout(() => pollRun(run.id), 500);
  } catch (error) {
    reportError(error);
  } finally {
    setBusy(button, false);
  }
});

byId("plan-summary").addEventListener("input", (event) => {
  if (state.run?.plan) state.run.plan.summary = event.currentTarget.value;
});
byId("plan-target").addEventListener("input", (event) => {
  if (state.run?.plan) state.run.plan.deployment_target = event.currentTarget.value;
});

byId("approve-plan").addEventListener("click", async () => {
  clearMessages();
  const button = byId("approve-plan");
  setBusy(button, true, "Starting agents…");
  try {
    const run = await api(`/api/generation/runs/${encodeURIComponent(state.run.id)}/approve`, {
      method: "POST",
      body: JSON.stringify({
        plan: state.run.plan,
        acknowledge_questions: byId("acknowledge-questions").checked,
      }),
    });
    updateRunView(run);
    state.pollTimer = setTimeout(() => pollRun(run.id), 500);
  } catch (error) {
    reportError(error);
  } finally {
    setBusy(button, false);
  }
});

byId("cancel-run").addEventListener("click", async () => {
  clearMessages();
  const button = byId("cancel-run");
  setBusy(button, true, "Cancelling…");
  try {
    const run = await api(`/api/generation/runs/${encodeURIComponent(state.run.id)}/cancel`, { method: "POST" });
    updateRunView(run);
  } catch (error) {
    reportError(error);
  } finally {
    setBusy(button, false);
  }
});

async function restartRun(action, buttonId) {
  clearMessages();
  const button = byId(buttonId);
  setBusy(button, true, action === "resume" ? "Resuming…" : "Retrying…");
  try {
    const run = await api(`/api/generation/runs/${encodeURIComponent(state.run.id)}/${action}`, { method: "POST" });
    updateRunView(run);
    state.pollTimer = setTimeout(() => pollRun(run.id), 500);
  } catch (error) {
    reportError(error);
  } finally {
    setBusy(button, false);
  }
}

byId("retry-run").addEventListener("click", () => restartRun("retry", "retry-run"));
byId("resume-run").addEventListener("click", () => restartRun("resume", "resume-run"));

byId("delete-run").addEventListener("click", async () => {
  if (!state.run || !window.confirm("Delete this saved generation run and its files?")) return;
  clearMessages();
  try {
    await api(`/api/generation/runs/${encodeURIComponent(state.run.id)}`, { method: "DELETE" });
    localStorage.removeItem(RUN_STORAGE_KEY);
    state.run = null;
    byId("run-panel").hidden = true;
    byId("upload-panel").hidden = false;
    reportNotice("Saved run deleted.");
  } catch (error) {
    reportError(error);
  }
});

byId("new-run").addEventListener("click", () => {
  stopPolling();
  clearMessages();
  state.run = null;
  localStorage.removeItem(RUN_STORAGE_KEY);
  byId("generation-form").reset();
  byId("deployment-target").value = "Local Python application (Python 3.12)";
  applyRoleDefaults();
  byId("selected-files").textContent = "No requirement documents selected.";
  byId("run-panel").hidden = true;
  byId("upload-panel").hidden = false;
});

async function start() {
  await Promise.all([loadAIStatus(), loadAIProviders()]);
  const savedRunId = localStorage.getItem(RUN_STORAGE_KEY);
  if (!savedRunId) return;
  try {
    const run = await api(`/api/generation/runs/${encodeURIComponent(savedRunId)}`);
    byId("upload-panel").hidden = true;
    updateRunView(run);
    if (run.status === "analyzing" || run.status === "generating") {
      state.pollTimer = setTimeout(() => pollRun(run.id), 500);
    }
  } catch (error) {
    localStorage.removeItem(RUN_STORAGE_KEY);
    if (error.status === 404) reportNotice("The previously saved run is no longer available. Start a new project.");
    else reportError(error);
  }
}

start();
