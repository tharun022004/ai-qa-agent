const state = {
  presets: [],
  runs: [],
  currentRunId: null,
  runEvents: null,
  replayEvents: null,
  files: [],
  selectedFile: null,
  availableSecretKeys: [],
  requiredSecretKeys: [],
  pendingApproval: null,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

async function api(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try { message = (await response.json()).detail || message; } catch (_) {}
    throw new Error(message);
  }
  return response;
}

function safeText(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = value == null ? "" : String(value);
  return node;
}

function splitLines(value) {
  return value.split(/\r?\n/).map((part) => part.trim()).filter(Boolean);
}

function addSecretRow(key = "", value = "") {
  const row = document.createElement("div");
  row.className = "secret-row";
  const keyInput = document.createElement("input");
  keyInput.type = "text";
  keyInput.placeholder = "ENV_KEY";
  keyInput.autocomplete = "off";
  keyInput.value = key;
  keyInput.setAttribute("aria-label", "Secret environment key");
  const valueInput = document.createElement("input");
  valueInput.type = "password";
  valueInput.placeholder = "Secret value";
  valueInput.autocomplete = "new-password";
  valueInput.value = value;
  valueInput.setAttribute("aria-label", "Secret value");
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "secret-remove";
  remove.textContent = "×";
  remove.title = "Remove secret";
  remove.addEventListener("click", () => row.remove());
  row.append(keyInput, valueInput, remove);
  $("#secret-rows").append(row);
}

function formSecrets() {
  const result = {};
  for (const row of $$(".secret-row")) {
    const [key, value] = row.querySelectorAll("input");
    if (key.value.trim() && value.value) result[key.value.trim()] = value.value;
  }
  return result;
}

async function loadPresets() {
  const response = await api("/api/presets");
  state.presets = await response.json();
  const select = $("#preset");
  for (const preset of state.presets) {
    const option = document.createElement("option");
    option.value = preset.id;
    option.textContent = preset.name;
    select.append(option);
  }
}

function loadPreset(id) {
  const preset = state.presets.find((item) => item.id === id);
  if (!preset) return;
  $("#start-url").value = preset.start_url || "";
  $("#test-name").value = preset.test_name || "";
  $("#steps").value = (preset.steps || []).join("\n");
  $("#assertions").value = (preset.expected_assertions || []).join("\n");
  $("#domains").value = "";
  $("#secret-rows").replaceChildren();
  for (const key of preset.required_secret_keys || []) addSecretRow(key);
}

function statusClass(status) {
  if (["COMPLETE", "PASS"].includes(status)) return "badge-pass";
  if (["FAIL", "TIMEOUT"].includes(status)) return "badge-fail";
  return "badge-neutral";
}

async function refreshRuns() {
  const response = await api("/api/runs");
  state.runs = await response.json();
  renderRuns();
}

function renderRuns() {
  const list = $("#recent-runs");
  list.replaceChildren();
  if (!state.runs.length) {
    list.append(safeText("p", "empty-note", "No runs yet."));
    return;
  }
  for (const run of state.runs) {
    const button = document.createElement("button");
    button.className = `recent-run${run.run_id === state.currentRunId ? " active" : ""}`;
    button.type = "button";
    button.append(safeText("strong", "", run.test_name));
    button.append(safeText("small", "", `${run.status} · ${run.start_url}`));
    button.addEventListener("click", () => selectRun(run.run_id));
    list.append(button);
  }
}

function setMetrics(run) {
  const telemetry = run.telemetry || {};
  $("#metric-status").textContent = run.replay_status && run.replay_status !== "PASS"
    ? `${run.status} / ${run.replay_status}` : run.status;
  $("#metric-name").textContent = run.test_name || "";
  $("#metric-input").textContent = telemetry.input_tokens || 0;
  $("#metric-output").textContent = telemetry.output_tokens || 0;
  $("#metric-calls").textContent = telemetry.llm_calls || 0;
  $("#metric-retry").textContent = telemetry.retry_tokens || 0;
  $("#start-replay").disabled = run.status !== "COMPLETE";
}

function eventMessage(eventName, data) {
  if (data.message) return data.message;
  if (eventName === "step") return `${data.action || "action"} · ${data.status || ""}`;
  if (eventName === "assertion") return `${data.command || "assertion"} · ${data.passed ? "passed" : "failed"}`;
  if (eventName === "proposal") return `LLM proposed ${data.proposed_status || "next action"}`;
  if (eventName === "approval_required") return `Approval required for ${data.operation || data.command}: ${data.expected_impact || ""}`;
  if (eventName === "approval_resolved") return `Approval ${data.decision || "resolved"}${data.approver_id ? ` by ${data.approver_id}` : ""}`;
  return JSON.stringify(data);
}

function renderApprovalPanel(pending) {
  state.pendingApproval = pending || null;
  const panel = $("#approval-panel");
  if (!panel) return;
  if (!pending) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  $("#approval-summary").textContent =
    `[${pending.risk_tier}] ${pending.command} (${pending.operation}) on "${pending.target_label || "target"}" ` +
    `at ${pending.page_url || "page"} — Impact: ${pending.expected_impact || ""} (hash: ${String(pending.action_hash || "").slice(0, 12)}…)`;
}

async function submitApprovalDecision(decision) {
  if (!state.currentRunId || !state.pendingApproval) return;
  const approverId = ($("#approver-id")?.value || "").trim();
  if (!approverId) {
    addTimelineEvent("error", { message: "Enter your Approver ID before submitting a decision." });
    return;
  }
  try {
    await api(`/api/runs/${state.currentRunId}/approval`, {
      method: "POST",
      body: JSON.stringify({
        action_hash: state.pendingApproval.action_hash,
        decision,
        approver_id: approverId,
      }),
    });
    renderApprovalPanel(null);
  } catch (error) {
    addTimelineEvent("error", { message: error.message });
  }
}

function addTimelineEvent(eventName, data) {
  const timeline = $("#timeline");
  timeline.querySelector(".empty-state")?.remove();
  const card = document.createElement("article");
  card.className = "timeline-event";
  const symbol = eventName === "error" ? "!" : eventName === "complete" ? "✓" : "•";
  card.append(safeText("span", "event-dot", symbol));
  const body = document.createElement("div");
  body.append(safeText("strong", "", eventName.replaceAll("_", " ")));
  body.append(safeText("p", "", eventMessage(eventName, data)));
  card.append(body);
  card.append(safeText("time", "", new Date().toLocaleTimeString()));
  timeline.append(card);
  timeline.scrollTop = timeline.scrollHeight;
}

function connectRunEvents(runId) {
  state.runEvents?.close();
  const events = new EventSource(`/api/runs/${runId}/events`);
  state.runEvents = events;
  $("#connection-state").textContent = "Streaming run events";
  for (const name of ["status", "turn", "proposal", "step", "assertion", "approval_required", "approval_resolved", "error", "complete"]) {
    events.addEventListener(name, async (event) => {
      const data = JSON.parse(event.data);
      addTimelineEvent(name, data);
      if (name === "approval_required") {
        renderApprovalPanel(data);
      } else if (name === "approval_resolved") {
        renderApprovalPanel(null);
      }
      if (data.status) $("#metric-status").textContent = data.status;
      const terminalStatus = data.status && ![
        "QUEUED", "RUNNING", "STARTING", "DISCOVERING", "PLANNING", "COMPILING", "WAITING_APPROVAL",
      ].includes(data.status);
      if (["complete", "error"].includes(name) || terminalStatus) {
        events.close();
        $("#connection-state").textContent = "Run stream complete";
        await refreshRuns();
        await selectRun(runId, false);
      }
    });
  }
  events.onerror = () => {
    $("#connection-state").textContent = "Reconnecting…";
  };
}

async function selectRun(runId, reconnect = true) {
  state.currentRunId = runId;
  renderRuns();
  try {
    const runResponse = await api(`/api/runs/${runId}`);
    const run = await runResponse.json();
    state.availableSecretKeys = run.available_secret_keys || [];
    state.requiredSecretKeys = run.required_secret_keys || [];
    setMetrics(run);
    renderApprovalPanel(run.pending_approval);
    if (reconnect) {
      $("#timeline").replaceChildren();
      connectRunEvents(runId);
    }
    await Promise.all([loadXpaths(runId), loadFiles(runId), loadActionLogButton(runId)]);
    renderReplaySecretPrompt();
    if (run.replay_status && run.replay_status !== "QUEUED") {
      $("#replay-badge").textContent = run.replay_status;
      $("#replay-badge").className = `badge ${statusClass(run.replay_status)}`;
      if (run.replay_duration_seconds != null) {
        $("#replay-duration").textContent = `${run.replay_duration_seconds}s`;
      }
    }
  } catch (error) {
    addTimelineEvent("error", { message: error.message });
  }
}

async function loadXpaths(runId) {
  const root = $("#xpath-groups");
  try {
    const response = await api(`/api/runs/${runId}/xpaths`);
    const groups = await response.json();
    root.replaceChildren();
    if (!groups.length) {
      const currentRun = state.runs.find((run) => run.run_id === runId);
      const pending = currentRun && ["QUEUED", "RUNNING"].includes(currentRun.status);
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.append(safeText(
        "h3",
        "",
        pending ? "Waiting for verified actions" : "No verified locators yet",
      ));
      empty.append(safeText(
        "p",
        "",
        pending
          ? "Page locators will appear when the action log is written."
          : "No verified actions were recorded for this run.",
      ));
      root.append(empty);
      return;
    }
    for (const group of groups) {
      const card = document.createElement("section");
      card.className = "xpath-group";
      const head = document.createElement("div");
      head.className = "xpath-group-head";
      const identity = document.createElement("div");
      identity.append(safeText("strong", "", group.page_object));
      identity.append(safeText("small", "", group.page_url));
      head.append(identity, safeText("span", "badge badge-neutral", `${group.items.length} locators`));
      card.append(head);
      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const table = document.createElement("table");
      table.className = "xpath-table";
      const thead = document.createElement("thead");
      const header = document.createElement("tr");
      for (const title of ["Element", "Step", "Action", "XPath", "Stability", "Tier", "Verified", ""]) {
        header.append(safeText("th", "", title));
      }
      thead.append(header);
      table.append(thead);
      const tbody = document.createElement("tbody");
      for (const item of group.items) {
        const row = document.createElement("tr");
        row.append(safeText("td", "", item.element_ref || "—"));
        row.append(safeText("td", "", item.step_id));
        row.append(safeText("td", "", item.action));
        row.append(safeText("td", "xpath-value", item.xpath));
        row.append(safeText("td", "", item.stability_score));
        row.append(safeText("td", "", item.rule_tier));
        row.append(safeText("td", "", item.verification_status));
        const copyCell = document.createElement("td");
        const copy = safeText("button", "copy-xpath", "Copy");
        copy.type = "button";
        copy.addEventListener("click", () => navigator.clipboard.writeText(item.xpath));
        copyCell.append(copy);
        row.append(copyCell);
        tbody.append(row);
      }
      table.append(tbody);
      wrap.append(table);
      card.append(wrap);
      root.append(card);
    }
    filterXpaths();
  } catch (error) {
    root.replaceChildren(safeText("p", "empty-note", error.message));
  }
}

function filterXpaths() {
  const term = $("#xpath-search").value.toLowerCase();
  for (const group of $$(".xpath-group")) {
    group.hidden = !group.textContent.toLowerCase().includes(term);
  }
}

async function loadFiles(runId) {
  const tree = $("#file-tree");
  try {
    const response = await api(`/api/runs/${runId}/files`);
    state.files = await response.json();
    tree.replaceChildren();
    if (!state.files.length) {
      tree.append(safeText("p", "empty-note", "Generated files will appear here."));
      return;
    }
    for (const file of state.files) {
      const button = safeText("button", "file-item", file.path);
      button.type = "button";
      button.classList.toggle("active", state.selectedFile === file.path);
      button.addEventListener("click", () => loadFile(runId, file.path));
      tree.append(button);
    }
  } catch (error) {
    tree.replaceChildren(safeText("p", "empty-note", error.message));
  }
  $("#download-suite").href = `/api/runs/${runId}/download`;
  $("#download-suite").classList.remove("disabled");
  $("#view-action-log").disabled = false;
}

async function loadFile(runId, path) {
  try {
    const response = await api(`/api/runs/${runId}/files/${path.split("/").map(encodeURIComponent).join("/")}`);
    const data = await response.json();
    state.selectedFile = path;
    $("#current-file").textContent = data.path;
    $("#code-view code").textContent = data.content;
    $("#copy-file").disabled = false;
    $$(".file-item").forEach((item) => item.classList.toggle("active", item.textContent === path));
  } catch (error) {
    $("#code-view code").textContent = error.message;
  }
}

async function loadActionLogButton(runId) {
  $("#view-action-log").onclick = async () => {
    try {
      const response = await api(`/api/runs/${runId}/action-log`);
      const data = await response.json();
      state.selectedFile = "action_log.json";
      $("#current-file").textContent = "action_log.json (sanitized)";
      $("#code-view code").textContent = JSON.stringify(data, null, 2);
      $("#copy-file").disabled = false;
    } catch (error) {
      $("#code-view code").textContent = error.message;
    }
  };
}

function renderReplaySecretPrompt() {
  const prompt = $("#replay-secret-prompt");
  prompt.replaceChildren();
  const missing = state.requiredSecretKeys.filter(
    (key) => !state.availableSecretKeys.includes(key),
  );
  for (const key of missing) {
    prompt.append(safeText("label", "field-label", `${key} (needed for replay)`));
    const input = document.createElement("input");
    input.type = "password";
    input.autocomplete = "new-password";
    input.dataset.secretKey = key;
    input.placeholder = "Enter value for this replay only";
    prompt.append(input);
  }
}

function replaySecretOverrides() {
  const values = {};
  for (const input of $$("#replay-secret-prompt input[data-secret-key]")) {
    if (input.value) values[input.dataset.secretKey] = input.value;
  }
  return values;
}

function connectReplayEvents(runId) {
  state.replayEvents?.close();
  const source = new EventSource(`/api/runs/${runId}/replay/events`);
  state.replayEvents = source;
  $("#terminal code").textContent = "";
  for (const name of ["replay_status", "replay_output", "replay_complete"]) {
    source.addEventListener(name, (event) => {
      const data = JSON.parse(event.data);
      if (name === "replay_output") {
        $("#terminal code").textContent += `${data.line || ""}\n`;
        $("#terminal").scrollTop = $("#terminal").scrollHeight;
      } else {
        $("#replay-badge").textContent = data.status || "Running";
        $("#replay-badge").className = `badge ${statusClass(data.status)}`;
      }
      if (name === "replay_complete") {
        source.close();
        $("#replay-duration").textContent = `${data.duration_seconds ?? 0}s · 0 tokens`;
        selectRun(runId, false);
      }
    });
  }
  source.onerror = () => source.close();
}

async function startReplay() {
  if (!state.currentRunId) return;
  try {
    const visibleBrowser = $("#visible-browser").checked;
    const developerConfirmed = Boolean($("#confirm-headed-replay")?.checked);
    if (visibleBrowser && !developerConfirmed) {
      addTimelineEvent("error", {
        message: "Check the developer confirmation box before launching headed host Chrome replay.",
      });
      return;
    }
    $("#start-replay").disabled = true;
    const secrets = replaySecretOverrides();
    const response = await api(`/api/runs/${state.currentRunId}/replay`, {
      method: "POST",
      body: JSON.stringify({
        visible_browser: visibleBrowser,
        execution_mode: "local",
        developer_confirmed: developerConfirmed,
        secrets,
      }),
    });
    $$("#replay-secret-prompt input").forEach((input) => { input.value = ""; });
    const result = await response.json();
    $("#replay-badge").textContent = result.replay_status;
    $("#replay-badge").className = "badge badge-neutral";
    connectReplayEvents(state.currentRunId);
  } catch (error) {
    $("#replay-badge").textContent = "Failed";
    addTimelineEvent("error", { message: error.message });
  } finally {
    $("#start-replay").disabled = false;
  }
}

async function submitRun(event) {
  event.preventDefault();
  $("#form-error").textContent = "";
  const secrets = formSecrets();
  const models = $("#fallback-models").value.split(",").map((item) => item.trim()).filter(Boolean);
  const payload = {
    start_url: $("#start-url").value.trim(),
    test_name: $("#test-name").value.trim(),
    steps: splitLines($("#steps").value),
    expected_assertions: splitLines($("#assertions").value),
    extra_allowed_domains: $("#domains").value.trim() || null,
    secrets,
    llm_base_url: $("#llm-base").value.trim(),
    llm_model: $("#llm-model").value.trim(),
    llm_fallback_models: models,
    llm_api_key: $("#api-key").value,
    headed_discovery: $("#headed-discovery").checked,
  };
  try {
    $("#start-run").disabled = true;
    const response = await api("/api/runs", { method: "POST", body: JSON.stringify(payload) });
    const result = await response.json();
    $("#api-key").value = "";
    $$("#secret-rows input[type=password]").forEach((input) => { input.value = ""; });
    $("#timeline").replaceChildren();
    await refreshRuns();
    await selectRun(result.run_id);
    $("#tab-progress").classList.add("active");
    $$(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.tab === "progress"));
    $$(".tab-content").forEach((tab) => tab.classList.toggle("active", tab.id === "tab-progress"));
  } catch (error) {
    $("#form-error").textContent = error.message;
  } finally {
    $("#start-run").disabled = false;
  }
}

function setupTabs() {
  $$(".tab").forEach((button) => button.addEventListener("click", () => {
    $$(".tab").forEach((item) => item.classList.toggle("active", item === button));
    $$(".tab-content").forEach((item) => item.classList.toggle("active", item.id === `tab-${button.dataset.tab}`));
  }));
}

async function init() {
  setupTabs();
  $("#add-secret").addEventListener("click", () => addSecretRow());
  $("#preset").addEventListener("change", (event) => loadPreset(event.target.value));
  $("#run-form").addEventListener("submit", submitRun);
  $("#refresh-runs").addEventListener("click", refreshRuns);
  $("#xpath-search").addEventListener("input", filterXpaths);
  $("#copy-file").addEventListener("click", () => navigator.clipboard.writeText($("#code-view code").textContent));
  $("#start-replay").addEventListener("click", startReplay);
  $("#approve-action")?.addEventListener("click", () => submitApprovalDecision("approved"));
  $("#reject-action")?.addEventListener("click", () => submitApprovalDecision("rejected"));
  try {
    await Promise.all([loadPresets(), refreshRuns()]);
  } catch (error) {
    $("#form-error").textContent = error.message;
  }
  addSecretRow();
}

document.addEventListener("DOMContentLoaded", init);
