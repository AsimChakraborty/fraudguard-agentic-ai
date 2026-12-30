const TOKEN_KEY = "fraudguard.ui.token";
const ROLE_ACCESS = {
  api_client: ["submit", "lookup"],
  investigator: ["cases", "lookup"],
  auditor: ["cases", "lookup"],
  admin: ["submit", "cases", "lookup"],
  ml_engineer: [],
};

const VIEW_META = {
  submit: { eyebrow: "Intake / 01", title: "New transaction" },
  cases: { eyebrow: "Case ledger / 02", title: "Case ledger" },
  "case": { eyebrow: "Case ledger / Dossier", title: "Case dossier" },
  lookup: { eyebrow: "Records / 03", title: "Transaction lookup" },
};

const STATUS_META = {
  pending_investigation: { label: "Queued", tone: "neutral" },
  investigating: { label: "Investigating", tone: "info" },
  pending_human_review: { label: "Awaiting review", tone: "warn" },
  confirmed_fraud: { label: "Confirmed fraud", tone: "danger" },
  not_fraud: { label: "Not fraud", tone: "ok" },
  inconclusive: { label: "Inconclusive", tone: "muted" },
  error: { label: "Agent error", tone: "danger" },
};

const CASE_FILTERS = [
  { key: "all", label: "All", test: () => true },
  {
    key: "pending_human_review",
    label: "Awaiting review",
    test: (c) => c.status === "pending_human_review",
  },
  {
    key: "active",
    label: "In progress",
    test: (c) => ["pending_investigation", "investigating"].includes(c.status),
  },
  {
    key: "closed",
    label: "Closed",
    test: (c) => ["confirmed_fraud", "not_fraud", "inconclusive"].includes(c.status),
  },
  { key: "error", label: "Error", test: (c) => c.status === "error" },
];

const OUTCOME_OPTIONS = [
  {
    value: "confirmed_fraud",
    label: "Confirm fraud",
    help: "Evidence supports fraud; close the case as confirmed.",
  },
  {
    value: "not_fraud",
    label: "Not fraud",
    help: "Evidence clears the transaction; close as legitimate.",
  },
  {
    value: "inconclusive",
    label: "Inconclusive",
    help: "Evidence is insufficient for a final fraud determination.",
  },
];

const state = {
  token: null,
  principal: null,
  view: null,
  cases: [],
  casesTotal: 0,
  casesStale: true,
  caseFilter: "all",
  activeCaseId: null,
  submit: null,
  lookup: null,
  deferredInstall: null,
  pollTimer: null,
  healthTimer: null,
};

class ApiError extends Error {
  constructor(status, message, data = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function fmtDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function fmtDateTimeInput(date) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fmtMoney(amount, currency = "USD") {
  const numeric = Number(amount);
  if (!Number.isFinite(numeric)) return `${amount ?? "—"} ${currency ?? ""}`.trim();
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency: currency || "USD",
    }).format(numeric);
  } catch {
    return `${numeric.toFixed(2)} ${currency ?? ""}`.trim();
  }
}

function fmtScore(score) {
  const numeric = Number(score);
  if (!Number.isFinite(numeric)) return "—";
  return `${(numeric * 100).toFixed(1)}%`;
}

function shortHash(text) {
  const value = String(text ?? "");
  return value.length > 18 ? `${value.slice(0, 10)}…${value.slice(-6)}` : value;
}

function uid(prefix) {
  const random = Math.random().toString(36).slice(2, 8);
  return `${prefix}_${Date.now().toString(36)}_${random}`;
}

function statusStamp(status, extraClass = "") {
  const meta = STATUS_META[status] || { label: status || "Unknown", tone: "neutral" };
  const cls = `stamp stamp--${meta.tone} ${extraClass}`.trim();
  return `<span class="${cls}">${esc(meta.label)}</span>`;
}

function scoreMeter(score) {
  const numeric = Math.max(0, Math.min(1, Number(score) || 0));
  const muted = numeric < 0.3 ? " meter--muted" : "";
  return `<div class="meter${muted}" role="img" aria-label="Model risk score ${esc(fmtScore(numeric))}">
    <span style="width: ${(numeric * 100).toFixed(1)}%"></span>
  </div>`;
}

/* ---------- Auth ---------- */

function decodeJwt(token) {
  const parts = String(token).split(".");
  if (parts.length !== 3) throw new Error("Token must be a three-part JWT.");
  try {
    const payloadPart = parts[1].replaceAll("-", "+").replaceAll("_", "/");
    const padded = payloadPart.padEnd(payloadPart.length + ((4 - (payloadPart.length % 4)) % 4), "=");
    const bytes = Uint8Array.from(atob(padded), (char) => char.charCodeAt(0));
    const payload = JSON.parse(new TextDecoder().decode(bytes));
    if (!payload.sub || !payload.role) throw new Error("Token is missing subject or role.");
    if (payload.exp && payload.exp * 1000 < Date.now()) {
      throw new Error("Token is expired. Mint a fresh one.");
    }
    return payload;
  } catch (error) {
    if (error instanceof Error && error.message.includes("Token")) throw error;
    throw new Error("Token is not a readable JWT.");
  }
}

function can(view) {
  const role = state.principal?.role;
  return Boolean(role && (ROLE_ACCESS[role] || []).includes(view));
}

function showAuth(message = "") {
  $("#appShell").hidden = true;
  $("#authGate").hidden = false;
  const errorEl = $("#authError");
  if (message) {
    errorEl.textContent = message;
    errorEl.hidden = false;
  } else {
    errorEl.hidden = true;
    errorEl.textContent = "";
  }
  window.setTimeout(() => $("#tokenInput").focus(), 30);
}

function enterConsole() {
  const { principal } = state;
  $("#authGate").hidden = true;
  $("#appShell").hidden = false;
  $("#userSubject").textContent = principal.sub;
  $("#userRole").textContent = principal.role;
  $("#userAvatar").textContent = principal.sub.slice(0, 2);

  $$(".nav-item").forEach((button) => {
    button.hidden = !can(button.dataset.view);
  });

  const allowed = ROLE_ACCESS[principal.role] || [];
  if (allowed.length === 0) {
    setTopMeta("Access", "No console views for this role");
    $$(".view").forEach((view) => {
      view.hidden = true;
    });
    $("#main").innerHTML = `<div class="empty-state">
      <p class="eyebrow">Role · ${esc(principal.role)}</p>
      <h2>This token has no console views</h2>
      <p class="muted">Mint an <code>api_client</code>, <code>investigator</code>,
      <code>auditor</code>, or <code>admin</code> token to use the casework console.</p>
    </div>`;
    return;
  }
  showView(allowed[0]);
}

function signOut(clearToken = true) {
  if (state.pollTimer) window.clearTimeout(state.pollTimer);
  state.pollTimer = null;
  state.token = null;
  state.principal = null;
  state.view = null;
  state.cases = [];
  state.casesStale = true;
  state.activeCaseId = null;
  state.submit = null;
  state.lookup = null;
  if (clearToken) window.localStorage.removeItem(TOKEN_KEY);
  showAuth();
}

function initAuth() {
  const stored = window.localStorage.getItem(TOKEN_KEY);
  if (!stored) {
    showAuth();
    return;
  }
  try {
    const principal = decodeJwt(stored);
    state.token = stored;
    state.principal = principal;
    enterConsole();
  } catch {
    window.localStorage.removeItem(TOKEN_KEY);
    showAuth("Stored token could not be read. Paste a fresh token.");
  }
}

/* ---------- API ---------- */

async function api(path, { method = "GET", body, auth = true } = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (auth && state.token) headers.Authorization = `Bearer ${state.token}`;
  let response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Network unavailable. Check that the API is running.");
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    const detail = data?.detail;
    let message = `Request failed (${response.status})`;
    if (typeof detail === "string") {
      message = detail;
    } else if (Array.isArray(detail)) {
      message = detail
        .map((item) => {
          const location = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "field";
          return `${location || "field"}: ${item.msg || "invalid value"}`;
        })
        .join("; ");
    }
    if (response.status === 401 && auth && state.token) {
      signOut();
      showAuth("Your token was rejected (401). Mint a fresh one and try again.");
    }
    throw new ApiError(response.status, message, data);
  }
  return data;
}

/* ---------- Toast ---------- */

function showToast(message, tone = "info") {
  const stack = $("#toastStack");
  const toast = document.createElement("div");
  toast.className = `toast toast--${tone}`;
  toast.textContent = message;
  stack.appendChild(toast);
  window.setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(6px)";
    toast.style.transition = "opacity 180ms ease, transform 180ms ease";
    window.setTimeout(() => toast.remove(), 220);
  }, 4200);
}

/* ---------- Navigation ---------- */

function setTopMeta(eyebrow, title) {
  $("#viewEyebrow").textContent = eyebrow;
  $("#viewTitle").textContent = title;
  document.title = `${title} · FraudGuard Casework`;
}

function showView(viewName, { focus = true } = {}) {
  if (!can(viewName === "case" ? "cases" : viewName)) return;
  if (state.pollTimer) window.clearTimeout(state.pollTimer);
  state.pollTimer = null;
  state.view = viewName;

  $$(".view").forEach((section) => {
    section.hidden = section.id !== `view-${viewName}`;
  });
  const navView = viewName === "case" ? "cases" : viewName;
  $$(".nav-item").forEach((button) => {
    if (button.dataset.view === navView) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  const meta = VIEW_META[viewName] || VIEW_META.cases;
  setTopMeta(meta.eyebrow, meta.title);
  if (focus) {
    $("#main").focus({ preventScroll: true });
    window.scrollTo({ top: 0, behavior: "auto" });
  }
  if (viewName === "cases") loadCases();
  if (viewName === "case" && state.activeCaseId) loadCase(state.activeCaseId);
  if (viewName === "submit" && $("#txnId") && !$("#txnId").value) fillTransactionSample();
}

/* ---------- Submit view ---------- */

function fillTransactionSample() {
  const stamp = uid("txn");
  const now = new Date();
  $("#txnId").value = stamp;
  $("#customerId").value = `customer_${Math.floor(Math.random() * 900 + 100)}`;
  $("#amount").value = (Math.round((Math.random() * 4500 + 50) * 100) / 100).toFixed(2);
  $("#currency").value = "USD";
  $("#txnTimestamp").value = fmtDateTimeInput(now);
  $("#merchantId").value = `merchant_${Math.floor(Math.random() * 90 + 10)}`;
  $("#merchantCategory").value = "electronics";
  $("#paymentChannel").value = "online";
  $("#country").value = "US";
  $("#deviceId").value = `device_${Math.floor(Math.random() * 9000 + 1000)}`;
  $("#submitError").hidden = true;
}

function collectTransactionForm() {
  const timestampValue = $("#txnTimestamp").value;
  const parsed = timestampValue ? new Date(timestampValue) : null;
  if (!parsed || Number.isNaN(parsed.getTime())) {
    throw new Error("Enter a valid transaction timestamp.");
  }
  return {
    transaction_id: $("#txnId").value.trim(),
    customer_id: $("#customerId").value.trim(),
    amount: Number($("#amount").value),
    currency: $("#currency").value.trim().toUpperCase(),
    transaction_timestamp: parsed.toISOString(),
    merchant_id: $("#merchantId").value.trim(),
    merchant_category: $("#merchantCategory").value.trim(),
    payment_channel: $("#paymentChannel").value,
    country: $("#country").value.trim().toUpperCase(),
    device_id: $("#deviceId").value.trim(),
  };
}

function renderSubmitResult() {
  const panel = $("#submitResult");
  const info = state.submit;
  if (!info) {
    panel.innerHTML = `<p class="muted">No transaction submitted in this session yet.</p>
      <p class="small muted">After acceptance the console polls for the worker's stored
      prediction and, if permitted, finds the matching case.</p>`;
    return;
  }
  const accepted = info.response?.status === "accepted";
  let html = `<div class="result-card">
    <div class="score-row">
      <strong>${accepted ? "Accepted for scoring" : "Duplicate acknowledged"}</strong>
      <span class="stamp stamp--${accepted ? "ok" : "neutral"}">${esc(info.response?.status || "sent")}</span>
    </div>
    <p class="small muted">${esc(info.response?.message || "")}</p>
    <dl class="kv-list">
      <div><dt>Transaction</dt><dd>${esc(info.transactionId)}</dd></div>
    </dl>
  </div>`;

  if (info.error) {
    html += `<p class="field-error" role="alert">${esc(info.error)}</p>`;
  } else if (info.prediction) {
    const prediction = info.prediction;
    html += `<div class="result-card">
      <div class="score-row">
        <span class="eyebrow">Model risk score</span>
        <span class="score-big">${esc(fmtScore(prediction.risk_score))}</span>
      </div>
      ${scoreMeter(prediction.risk_score)}
      <dl class="kv-list">
        <div><dt>Model</dt><dd>${esc(prediction.model_name)} · ${esc(prediction.model_version)}</dd></div>
        <div><dt>Thresholds</dt><dd>${esc(prediction.threshold_version)}</dd></div>
        <div><dt>Scored at</dt><dd>${esc(fmtDate(prediction.scored_at))}</dd></div>
      </dl>
      ${info.caseItem ? `<a class="btn btn--primary btn--small" href="#cases" data-open-case="${esc(info.caseItem.case_id)}">Open case dossier →</a>` : ""}
    </div>`;
    if (!info.caseItem && can("cases")) {
      html += `<p class="small muted">No linked case found yet. A case is created only when the score lands in the investigation band; the investigation worker also runs asynchronously.</p>`;
    } else if (!info.caseItem && !can("cases")) {
      html += `<p class="small muted">Case records require an investigator, auditor, or admin token.</p>`;
    }
  } else if (info.polling) {
    html += `<div class="result-card">
      <span class="eyebrow">Waiting for worker</span>
      <p class="small muted">Scoring job queued. Polling for the stored prediction…</p>
    </div>`;
  } else if (info.pending) {
    html += `<div class="result-card">
      <span class="eyebrow">Scoring pending</span>
      <p class="small muted">The worker has not stored a prediction yet. Confirm the scoring worker is running, then refresh.</p>
      <button class="btn btn--ghost btn--small" type="button" data-refresh-prediction="${esc(info.transactionId)}">Refresh prediction</button>
    </div>`;
  }
  panel.innerHTML = html;
}

async function findCaseForTransaction(transactionId) {
  if (!can("cases")) return null;
  try {
    const data = await api("/cases?limit=100&offset=0");
    return (data.items || []).find((item) => item.transaction_id === transactionId) || null;
  } catch {
    return null;
  }
}

async function refreshPrediction(transactionId, { attempts = 8, delay = 1200 } = {}) {
  const info = state.submit;
  if (!info || info.transactionId !== transactionId) return;
  info.polling = true;
  info.pending = false;
  info.error = null;
  renderSubmitResult();
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    if (!state.submit || state.submit.transactionId !== transactionId) return;
    try {
      const prediction = await api(`/transactions/${encodeURIComponent(transactionId)}/prediction`);
      const caseItem = await findCaseForTransaction(transactionId);
      if (!state.submit || state.submit.transactionId !== transactionId) return;
      state.submit.prediction = prediction;
      state.submit.caseItem = caseItem;
      state.submit.polling = false;
      state.submit.pending = false;
      renderSubmitResult();
      return;
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 404) {
        if (state.submit?.transactionId === transactionId) {
          state.submit.polling = false;
          state.submit.pending = false;
          state.submit.error = error.message || "Could not load prediction.";
          renderSubmitResult();
        }
        return;
      }
      if (attempt < attempts - 1) await sleep(delay);
    }
  }
  if (state.submit && state.submit.transactionId === transactionId) {
    state.submit.polling = false;
    state.submit.pending = true;
    renderSubmitResult();
  }
}

async function handleTransactionSubmit(event) {
  event.preventDefault();
  const form = $("#transactionForm");
  const errorEl = $("#submitError");
  errorEl.hidden = true;
  if (!form.checkValidity()) {
    form.reportValidity();
    return;
  }
  let payload;
  try {
    payload = collectTransactionForm();
  } catch (error) {
    errorEl.textContent = error.message;
    errorEl.hidden = false;
    return;
  }
  const button = $("#submitTxnBtn");
  button.disabled = true;
  button.textContent = "Submitting…";
  try {
    const response = await api("/transactions", { method: "POST", body: payload });
    state.submit = {
      transactionId: payload.transaction_id,
      response,
      prediction: null,
      caseItem: null,
      polling: false,
      pending: false,
      error: null,
    };
    renderSubmitResult();
    showToast(
      response.status === "accepted"
        ? "Transaction stored and queued for scoring."
        : "Identical transaction already stored; existing job remains.",
      "ok"
    );
    button.disabled = false;
    button.textContent = "Submit for scoring";
    refreshPrediction(payload.transaction_id);
  } catch (error) {
    button.disabled = false;
    button.textContent = "Submit for scoring";
    const message = error instanceof Error ? error.message : "Submission failed.";
    errorEl.textContent = message;
    errorEl.hidden = false;
    showToast(message, "error");
  }
}

/* ---------- Cases ledger ---------- */

function renderCaseStats() {
  const all = state.cases;
  const awaiting = all.filter((c) => c.status === "pending_human_review").length;
  const active = all.filter((c) => ["pending_investigation", "investigating"].includes(c.status)).length;
  const closed = all.filter((c) => ["confirmed_fraud", "not_fraud", "inconclusive"].includes(c.status)).length;
  $("#caseStats").innerHTML = `
    <div class="stat"><span>Total loaded</span><strong>${esc(state.casesTotal || all.length)}</strong></div>
    <div class="stat stat--signal"><span>Awaiting review</span><strong>${esc(awaiting)}</strong></div>
    <div class="stat"><span>In progress</span><strong>${esc(active)}</strong></div>
    <div class="stat"><span>Closed</span><strong>${esc(closed)}</strong></div>`;
}

function renderCaseFilters() {
  const container = $("#caseFilters");
  container.innerHTML = CASE_FILTERS.map((filter) => {
    const count = state.cases.filter(filter.test).length;
    return `<button class="filter-chip" type="button" data-filter="${esc(filter.key)}"
      aria-pressed="${state.caseFilter === filter.key ? "true" : "false"}">
      ${esc(filter.label)} <span class="count">${esc(count)}</span>
    </button>`;
  }).join("");
}

function renderCaseLedger() {
  const container = $("#caseLedger");
  const filter = CASE_FILTERS.find((item) => item.key === state.caseFilter) || CASE_FILTERS[0];
  const rows = state.cases.filter(filter.test);

  if (state.cases.length === 0) {
    container.innerHTML = `<div class="empty-state">
      <p class="eyebrow">Ledger empty</p>
      <h2>No investigation cases yet</h2>
      <p class="muted">Cases appear when the scoring worker routes a transaction to the
      investigation band. The synthetic feature bridge usually scores near zero; lower
      the placeholder thresholds temporarily in <code>policies/thresholds/v1.yaml</code>
      and restart the scoring worker to exercise the full path.</p>
      <button class="btn btn--ghost btn--small" type="button" id="emptyRefreshCases">Refresh ledger</button>
    </div>`;
    return;
  }
  if (rows.length === 0) {
    container.innerHTML = `<div class="empty-state">
      <p class="eyebrow">Filter</p>
      <h2>No cases in this view</h2>
      <p class="muted">Switch to <strong>All</strong> to see the full ledger.</p>
    </div>`;
    return;
  }
  container.innerHTML = rows
    .map((item, index) => {
      const position = String(index + 1).padStart(2, "0");
      return `<button class="case-row" type="button" data-open-case="${esc(item.case_id)}">
        <span class="case-row-index">${esc(position)}</span>
        <span class="case-row-main">
          <span class="case-row-id">${esc(item.case_id)}</span>
          <span class="case-row-txn">txn ${esc(item.transaction_id)}</span>
        </span>
        ${statusStamp(item.status, "stamp--stamp")}
        <span class="case-row-date">${esc(fmtDate(item.created_at))}</span>
        <span class="case-row-arrow" aria-hidden="true">→</span>
      </button>`;
    })
    .join("");
}

async function loadCases({ silent = false } = {}) {
  if (!can("cases")) return;
  const container = $("#caseLedger");
  if (!silent) {
    container.innerHTML = `<div class="skeleton" aria-hidden="true"></div>
      <div class="skeleton" aria-hidden="true"></div>
      <div class="skeleton" aria-hidden="true"></div>`;
  }
  try {
    const data = await api("/cases?limit=100&offset=0");
    state.cases = data.items || [];
    state.casesTotal = data.total ?? state.cases.length;
    state.casesStale = false;
    renderCaseStats();
    renderCaseFilters();
    renderCaseLedger();
  } catch (error) {
    if (state.view !== "cases") return;
    container.innerHTML = `<div class="empty-state">
      <p class="eyebrow">Request failed</p>
      <h2>Could not load the case ledger</h2>
      <p class="muted">${esc(error.message || "Unknown error")}</p>
      <button class="btn btn--ghost btn--small" type="button" id="retryCases">Try again</button>
    </div>`;
  }
}

/* ---------- Case dossier ---------- */

function evidenceTags(evidence) {
  if (!Array.isArray(evidence) || evidence.length === 0) return "";
  return `<div class="evidence-tags">${evidence
    .map((ref) => `<span class="tag">${esc(ref)}</span>`)
    .join("")}</div>`;
}

function renderReportPaper(report, status) {
  const data = report.report_json || {};
  const model = data.model || {};
  const modelOutputs = Array.isArray(data.model_outputs) ? data.model_outputs : [];
  const observedFacts = Array.isArray(data.observed_facts) ? data.observed_facts : [];
  const findings = Array.isArray(data.findings) ? data.findings : [];
  const hypotheses = Array.isArray(data.hypotheses) ? data.hypotheses : [];
  const policyRefs = Array.isArray(data.policy_references) ? data.policy_references : [];
  const limitations = Array.isArray(data.limitations) ? data.limitations : [];
  const missing = Array.isArray(data.missing_evidence) ? data.missing_evidence : [];

  const sections = [];
  sections.push(`<div class="recommendation">
    <p class="eyebrow">Agent recommendation</p>
    <p>${esc(data.recommendation || "No recommendation recorded.")}</p>
  </div>`);

  if (observedFacts.length) {
    sections.push(`<section class="report-section">
      <h4><span>01</span>Observed facts</h4>
      <div class="fact-list">${observedFacts
        .map(
          (fact) => `<div class="fact-item">
            <p>${esc(fact.statement)}</p>
            ${evidenceTags(fact.evidence)}
          </div>`
        )
        .join("")}</div>
    </section>`);
  }

  if (findings.length) {
    sections.push(`<section class="report-section">
      <h4><span>02</span>Findings</h4>
      <div class="fact-list">${findings
        .map(
          (finding) => `<div class="finding-item">
            <span class="finding-type">${esc(finding.type || "finding")}</span>
            <p>${esc(finding.statement)}</p>
            ${evidenceTags(finding.evidence)}
          </div>`
        )
        .join("")}</div>
    </section>`);
  }

  if (hypotheses.length) {
    sections.push(`<section class="report-section">
      <h4><span>03</span>Hypotheses</h4>
      <div class="fact-list">${hypotheses
        .map(
          (hypothesis) => `<div class="hypothesis-item">
            <p>${esc(hypothesis.statement)}</p>
            ${hypothesis.rationale ? `<p class="small muted">${esc(hypothesis.rationale)}</p>` : ""}
            ${evidenceTags(hypothesis.evidence)}
          </div>`
        )
        .join("")}</div>
    </section>`);
  }

  sections.push(`<section class="report-section">
    <h4><span>04</span>Policy references</h4>
    ${
      policyRefs.length
        ? `<ul class="ref-list">${policyRefs
            .map(
              (ref) => `<li class="ref-item">
                <code>${esc(ref.document_id)}</code>
                <span class="ref-loc">${esc(ref.section || "section n/a")}${ref.page ? ` · p.${esc(ref.page)}` : ""}</span>
              </li>`
            )
            .join("")}</ul>`
        : `<p class="small muted">No policy passages were cited in this report.</p>`
    }
  </section>`);

  sections.push(`<section class="report-section">
    <h4><span>05</span>Model output</h4>
    <div class="fact-list">
      ${
        modelOutputs.length
          ? modelOutputs
              .map(
                (output) => `<div class="fact-item">
                  <p><strong>${esc(output.name)}</strong> v${esc(output.version)} — risk score ${esc(fmtScore(output.risk_score))}</p>
                  <div class="evidence-tags">
                    <span class="tag">thresholds ${esc(output.threshold_version)}</span>
                    <span class="tag">scored ${esc(fmtDate(output.scored_at))}</span>
                  </div>
                </div>`
              )
              .join("")
          : `<div class="fact-item">
              <p><strong>${esc(model.name || "Model")}</strong> ${esc(model.version || "")} — risk score ${esc(fmtScore(model.risk_score))}</p>
            </div>`
      }
    </div>
  </section>`);

  if (limitations.length) {
    sections.push(`<section class="report-section">
      <h4><span>06</span>Limitations</h4>
      <ul class="plain-list">${limitations
        .map((item) => `<li class="fact-item"><p class="small">${esc(item)}</p></li>`)
        .join("")}</ul>
    </section>`);
  }

  if (missing.length) {
    sections.push(`<section class="report-section">
      <h4><span>07</span>Missing evidence</h4>
      <ul class="plain-list">${missing
        .map((item) => `<li class="fact-item"><p class="small">${esc(item)}</p></li>`)
        .join("")}</ul>
    </section>`);
  }

  return `<article class="report-paper">
    <div class="report-head">
      <div>
        <p class="eyebrow">Investigation dossier · preliminary</p>
        <h3>Agent report</h3>
      </div>
      ${statusStamp(status)}
    </div>
    ${sections.join("")}
  </article>`;
}

function renderReviewBlock(caseItem, canReview) {
  if (caseItem.status === "pending_human_review") {
    if (!canReview) {
      return `<div class="aside-block">
        <p class="eyebrow">Human review</p>
        <h3>Awaiting an investigator</h3>
        <p class="notice">Your token is read-only here. Only an <code>investigator</code>
        token can record a final outcome.</p>
      </div>`;
    }
    return `<div class="aside-block">
      <p class="eyebrow">Human review</p>
      <h3>Record a decision</h3>
      <form class="review-form" id="reviewForm" novalidate>
        <fieldset class="outcome-options" style="border:0;padding:0;margin:0;">
          <legend class="small muted" style="margin-bottom:0.4rem;">Final outcome</legend>
          ${OUTCOME_OPTIONS.map(
            (option) => `<label class="outcome-option">
              <input type="radio" name="outcome" value="${esc(option.value)}" required />
              <span>
                <strong>${esc(option.label)}</strong>
                <small>${esc(option.help)}</small>
              </span>
            </label>`
          ).join("")}
        </fieldset>
        <label class="field">
          <span>Review notes (optional)</span>
          <textarea id="reviewNotes" name="review_notes" rows="4" maxlength="2000" placeholder="Why this outcome? Max 2000 characters."></textarea>
        </label>
        <p class="field-error" id="reviewError" role="alert" hidden></p>
        <button class="btn btn--primary btn--wide" type="submit" id="reviewSubmitBtn">Record decision</button>
      </form>
    </div>`;
  }

  if (["confirmed_fraud", "not_fraud", "inconclusive"].includes(caseItem.status)) {
    const signalTone = caseItem.status === "confirmed_fraud" ? " decision-record--signal" : "";
    return `<div class="aside-block">
      <p class="eyebrow">Recorded decision</p>
      <h3>Case closed</h3>
      <div class="decision-record${signalTone}">
        ${statusStamp(caseItem.status)}
        <p><strong>Reviewer:</strong> ${esc(caseItem.assigned_reviewer_id || "—")}</p>
        <p><strong>Recorded:</strong> ${esc(fmtDate(caseItem.reviewed_at))}</p>
        ${caseItem.review_notes ? `<p class="review-notes-saved">${esc(caseItem.review_notes)}</p>` : ""}
      </div>
    </div>`;
  }

  return `<div class="aside-block">
    <p class="eyebrow">Human review</p>
    <h3>Not reviewable yet</h3>
    <p class="notice">${esc(
      caseItem.status === "error"
        ? "This agent run failed. The worker retries transient failures; review becomes available after a report is stored."
        : "The investigation agent has not stored a report yet. Review unlocks at pending_human_review."
    )}</p>
  </div>`;
}

function renderCaseLoading() {
  $("#caseDetail").innerHTML = `<div class="skeleton" aria-hidden="true"></div>
    <div class="skeleton" style="margin-top:1rem;height:12rem" aria-hidden="true"></div>`;
}

function renderCaseDetail(caseItem, report, transaction, prediction) {
  const canReview = state.principal?.role === "investigator";
  const txnId = caseItem.transaction_id;
  const reportHtml = report
    ? renderReportPaper(report, caseItem.status)
    : `<div class="empty-state">
        <p class="eyebrow">Report</p>
        <h2>${caseItem.status === "error" ? "Investigation run failed" : "Report not ready yet"}</h2>
        <p class="muted">${
          caseItem.status === "error"
            ? "The worker marked this case as error and wrote an investigation_failed audit event. Check worker logs and the retry/DLQ queue."
            : "The investigation worker is still processing this case, or the job is queued. Refresh after a moment."
        }</p>
        <button class="btn btn--ghost btn--small" type="button" id="refreshCaseBtn">Refresh case</button>
      </div>`;

  const transactionHtml = transaction
    ? `<div class="aside-block">
        <p class="eyebrow">Transaction</p>
        <h3>${esc(fmtMoney(transaction.amount, transaction.currency))}</h3>
        <dl class="kv-list">
          <div><dt>ID</dt><dd>${esc(transaction.transaction_id)}</dd></div>
          <div><dt>Customer</dt><dd>${esc(transaction.customer_id)}</dd></div>
          <div><dt>Merchant</dt><dd>${esc(transaction.merchant_id)}</dd></div>
          <div><dt>Category</dt><dd>${esc(transaction.merchant_category)}</dd></div>
          <div><dt>Channel</dt><dd>${esc(transaction.payment_channel)}</dd></div>
          <div><dt>Country</dt><dd>${esc(transaction.country)}</dd></div>
          <div><dt>Device</dt><dd>${esc(transaction.device_id)}</dd></div>
          <div><dt>Transaction time</dt><dd>${esc(fmtDate(transaction.transaction_timestamp))}</dd></div>
        </dl>
      </div>`
    : "";

  const predictionHtml = prediction
    ? `<div class="aside-block model-output">
        <div>
          <p class="eyebrow">Model score</p>
          <h3>${esc(fmtScore(prediction.risk_score))}</h3>
        </div>
        ${scoreMeter(prediction.risk_score)}
        <dl class="kv-list">
          <div><dt>Model</dt><dd>${esc(prediction.model_name)} v${esc(prediction.model_version)}</dd></div>
          <div><dt>Thresholds</dt><dd>${esc(prediction.threshold_version)}</dd></div>
          <div><dt>Status</dt><dd>${esc(prediction.prediction_status)}</dd></div>
          <div><dt>Scored at</dt><dd>${esc(fmtDate(prediction.scored_at))}</dd></div>
        </dl>
      </div>`
    : "";

  const reportMeta = report
    ? `<div class="aside-block">
        <p class="eyebrow">Report provenance</p>
        <h3>Agent run</h3>
        <dl class="kv-list">
          <div><dt>Run ID</dt><dd title="${esc(report.agent_run_id)}">${esc(shortHash(report.agent_run_id))}</dd></div>
          <div><dt>Prompt</dt><dd>${esc(report.prompt_version)}</dd></div>
          <div><dt>Stored</dt><dd>${esc(fmtDate(report.created_at))}</dd></div>
        </dl>
      </div>`
    : "";

  $("#caseDetail").innerHTML = `
    <div class="dossier-head">
      <div>
        <p class="eyebrow">Case file</p>
        <h2>${esc(caseItem.case_id)}</h2>
        <div class="dossier-meta-line">
          <span>txn ${esc(txnId)}</span>
          <span>created ${esc(fmtDate(caseItem.created_at))}</span>
          <span>updated ${esc(fmtDate(caseItem.updated_at))}</span>
        </div>
      </div>
      ${statusStamp(caseItem.status, "stamp--stamp")}
    </div>
    <div class="dossier-grid">
      <div>${reportHtml}</div>
      <aside class="report-aside">
        ${renderReviewBlock(caseItem, canReview)}
        <div class="aside-block">
          <p class="eyebrow">Case metadata</p>
          <h3>Record</h3>
          <dl class="kv-list">
            <div><dt>Case ID</dt><dd title="${esc(caseItem.case_id)}">${esc(shortHash(caseItem.case_id))}</dd></div>
            <div><dt>Transaction</dt><dd>${esc(txnId)}</dd></div>
            <div><dt>Status</dt><dd>${esc(caseItem.status)}</dd></div>
            <div><dt>Reviewer</dt><dd>${esc(caseItem.assigned_reviewer_id || "—")}</dd></div>
            <div><dt>Reviewed at</dt><dd>${esc(fmtDate(caseItem.reviewed_at))}</dd></div>
          </dl>
        </div>
        ${predictionHtml}
        ${transactionHtml}
        ${reportMeta}
      </aside>
    </div>`;

  const reviewForm = $("#reviewForm");
  if (reviewForm) reviewForm.addEventListener("submit", (event) => handleReviewSubmit(event, caseItem.case_id));
}

async function loadCase(caseId) {
  state.activeCaseId = caseId;
  renderCaseLoading();
  let caseItem;
  try {
    caseItem = await api(`/cases/${encodeURIComponent(caseId)}`);
  } catch (error) {
    if (state.activeCaseId !== caseId) return;
    $("#caseDetail").innerHTML = `<div class="empty-state">
      <p class="eyebrow">Case unavailable</p>
      <h2>Could not open this case</h2>
      <p class="muted">${esc(error.message || "Unknown error")}</p>
      <button class="btn btn--ghost btn--small" type="button" data-open-view="cases">Back to ledger</button>
    </div>`;
    return;
  }
  if (state.activeCaseId !== caseId) return;

  const [reportResult, transactionResult, predictionResult] = await Promise.allSettled([
    api(`/cases/${encodeURIComponent(caseId)}/report`),
    api(`/transactions/${encodeURIComponent(caseItem.transaction_id)}`),
    api(`/transactions/${encodeURIComponent(caseItem.transaction_id)}/prediction`),
  ]);
  if (state.activeCaseId !== caseId) return;
  const report = reportResult.status === "fulfilled" ? reportResult.value : null;
  const transaction = transactionResult.status === "fulfilled" ? transactionResult.value : null;
  const prediction = predictionResult.status === "fulfilled" ? predictionResult.value : null;

  const existing = state.cases.find((item) => item.case_id === caseId);
  if (existing) Object.assign(existing, caseItem);
  renderCaseDetail(caseItem, report, transaction, prediction);
}

async function handleReviewSubmit(event, caseId) {
  event.preventDefault();
  const form = event.currentTarget;
  const errorEl = $("#reviewError");
  errorEl.hidden = true;
  const selected = form.querySelector('input[name="outcome"]:checked');
  if (!selected) {
    errorEl.textContent = "Choose a final outcome before recording the decision.";
    errorEl.hidden = false;
    return;
  }
  const notesValue = $("#reviewNotes").value.trim();
  const payload = { outcome: selected.value };
  if (notesValue) payload.review_notes = notesValue;

  const button = $("#reviewSubmitBtn");
  button.disabled = true;
  button.textContent = "Recording…";
  try {
    const updated = await api(`/cases/${encodeURIComponent(caseId)}/review`, {
      method: "POST",
      body: payload,
    });
    showToast(`Review recorded: ${STATUS_META[updated.status]?.label || updated.status}.`, "ok");
    state.casesStale = true;
    await loadCase(caseId);
  } catch (error) {
    if (button.isConnected) {
      button.disabled = false;
      button.textContent = "Record decision";
    }
    errorEl.textContent = error.message || "Could not record decision.";
    errorEl.hidden = false;
    showToast(error.message || "Could not record decision.", "error");
  }
}

/* ---------- Lookup ---------- */

function renderLookupEmpty() {
  $("#lookupResult").innerHTML = `<div class="empty-state">
    <p class="eyebrow">Lookup</p>
    <h2>Inspect any transaction</h2>
    <p class="muted">Enter an ID to see the stored transaction, the latest scoring
    result, and the linked case when your role can read cases.</p>
  </div>`;
}

function renderLookupResult() {
  const container = $("#lookupResult");
  const info = state.lookup;
  if (!info) {
    renderLookupEmpty();
    return;
  }
  if (info.loading) {
    container.innerHTML = `<div class="skeleton" aria-hidden="true"></div>
      <div class="skeleton" style="margin-top:0.8rem;height:9rem" aria-hidden="true"></div>`;
    return;
  }
  if (info.error) {
    container.innerHTML = `<div class="empty-state">
      <p class="eyebrow">Lookup failed</p>
      <h2>${esc(info.errorTitle || "Could not load transaction")}</h2>
      <p class="muted">${esc(info.error)}</p>
    </div>`;
    return;
  }
  const txn = info.transaction;
  const prediction = info.prediction;
  const caseItem = info.caseItem;

  const transactionCard = `<section class="lookup-card">
    <p class="eyebrow">Stored transaction</p>
    <h3>${esc(fmtMoney(txn.amount, txn.currency))}</h3>
    <dl class="kv-list">
      <div><dt>Transaction ID</dt><dd>${esc(txn.transaction_id)}</dd></div>
      <div><dt>Customer</dt><dd>${esc(txn.customer_id)}</dd></div>
      <div><dt>Merchant</dt><dd>${esc(txn.merchant_id)} · ${esc(txn.merchant_category)}</dd></div>
      <div><dt>Channel</dt><dd>${esc(txn.payment_channel)}</dd></div>
      <div><dt>Country</dt><dd>${esc(txn.country)}</dd></div>
      <div><dt>Device</dt><dd>${esc(txn.device_id)}</dd></div>
      <div><dt>Transaction time</dt><dd>${esc(fmtDate(txn.transaction_timestamp))}</dd></div>
      <div><dt>Stored at</dt><dd>${esc(fmtDate(txn.created_at))}</dd></div>
    </dl>
  </section>`;

  const predictionCard = `<section class="lookup-card">
    <p class="eyebrow">Scoring</p>
    ${
      prediction
        ? `<div class="score-row">
            <h3>Risk score</h3>
            <span class="score-big">${esc(fmtScore(prediction.risk_score))}</span>
          </div>
          ${scoreMeter(prediction.risk_score)}
          <dl class="kv-list">
            <div><dt>Model</dt><dd>${esc(prediction.model_name)} v${esc(prediction.model_version)}</dd></div>
            <div><dt>Thresholds</dt><dd>${esc(prediction.threshold_version)}</dd></div>
            <div><dt>Status</dt><dd>${esc(prediction.prediction_status)}</dd></div>
            <div><dt>Scored at</dt><dd>${esc(fmtDate(prediction.scored_at))}</dd></div>
          </dl>`
        : `<h3>Prediction not stored yet</h3>
          <p class="small muted">The scoring worker has not written a prediction. It may still be queued, or the worker is not running.</p>`
    }
  </section>`;

  const caseCard = can("cases")
    ? `<section class="lookup-card">
        <p class="eyebrow">Human review</p>
        ${
          caseItem
            ? `<h3>Linked case found</h3>
              ${statusStamp(caseItem.status, "stamp--stamp")}
              <dl class="kv-list">
                <div><dt>Case ID</dt><dd>${esc(caseItem.case_id)}</dd></div>
                <div><dt>Reviewer</dt><dd>${esc(caseItem.assigned_reviewer_id || "—")}</dd></div>
                <div><dt>Reviewed at</dt><dd>${esc(fmtDate(caseItem.reviewed_at))}</dd></div>
              </dl>
              <div class="lookup-actions">
                <a class="btn btn--primary btn--small" href="#cases" data-open-case="${esc(caseItem.case_id)}">Open case dossier →</a>
              </div>`
            : `<h3>No case found for this transaction</h3>
              <p class="small muted">No investigation case exists, or it is not among the latest 100 cases in the ledger.</p>`
        }
      </section>`
    : "";

  container.innerHTML = `<div class="lookup-grid">
    ${transactionCard}
    ${predictionCard}
    ${caseCard}
  </div>`;
}

async function handleLookup(event) {
  event.preventDefault();
  const input = $("#lookupId");
  const transactionId = input.value.trim();
  if (!transactionId) {
    input.focus();
    return;
  }
  state.lookup = { loading: true, transactionId };
  renderLookupResult();
  try {
    const transaction = await api(`/transactions/${encodeURIComponent(transactionId)}`);
    const [predictionResult, casesResult] = await Promise.allSettled([
      api(`/transactions/${encodeURIComponent(transactionId)}/prediction`),
      can("cases") ? api("/cases?limit=100&offset=0") : Promise.resolve(null),
    ]);
    const prediction =
      predictionResult.status === "fulfilled" ? predictionResult.value : null;
    let caseItem = null;
    if (casesResult.status === "fulfilled" && casesResult.value) {
      caseItem =
        (casesResult.value.items || []).find(
          (item) => item.transaction_id === transactionId
        ) || null;
    }
    state.lookup = { loading: false, transactionId, transaction, prediction, caseItem };
    renderLookupResult();
  } catch (error) {
    const notFound = error instanceof ApiError && error.status === 404;
    state.lookup = {
      loading: false,
      transactionId,
      errorTitle: notFound ? "Transaction not found" : "Could not load transaction",
      error: notFound
        ? "No stored transaction matches that ID."
        : error.message || "Unknown error",
    };
    renderLookupResult();
  }
}

/* ---------- Health / PWA ---------- */

async function checkHealth() {
  const dot = $("#stackDot");
  const label = $("#stackLabel");
  const pill = $("#connectionPill");
  if (!dot) return;
  if (!navigator.onLine) {
    dot.className = "status-dot is-bad";
    label.textContent = "Browser offline";
    pill.textContent = "Offline";
    pill.classList.add("is-bad");
    return;
  }
  try {
    const response = await fetch("/ready", { cache: "no-store" });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    const checks = data?.checks || {};
    const down = Object.entries(checks)
      .filter(([, value]) => value !== "ok")
      .map(([name]) => name);
    if (response.ok) {
      dot.className = "status-dot is-ok";
      label.textContent = "Stack ready";
      pill.textContent = "API online";
      pill.classList.remove("is-bad");
      pill.title = "PostgreSQL, RabbitMQ, and Qdrant are ready";
    } else {
      dot.className = "status-dot is-bad";
      label.textContent = `Degraded: ${down.join(", ") || "dependency"}`;
      pill.textContent = "API degraded";
      pill.classList.add("is-bad");
      pill.title = down.length ? `Unavailable: ${down.join(", ")}` : "Dependency check failed";
    }
  } catch {
    dot.className = "status-dot is-bad";
    label.textContent = "API unreachable";
    pill.textContent = "API offline";
    pill.classList.add("is-bad");
  }
}

function updateOnlineState() {
  $("#offlineBanner").hidden = navigator.onLine;
  checkHealth();
}

function setupPwa() {
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./sw.js", { scope: "./" }).catch(() => {
        /* Service worker is an enhancement; the console still works without it. */
      });
    });
  }
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    state.deferredInstall = event;
    const button = $("#installBtn");
    if (button) button.hidden = false;
  });
  const button = $("#installBtn");
  if (button) {
    button.addEventListener("click", async () => {
      if (!state.deferredInstall) return;
      state.deferredInstall.prompt();
      try {
        await state.deferredInstall.userChoice;
      } finally {
        state.deferredInstall = null;
        button.hidden = true;
      }
    });
  }
  window.addEventListener("appinstalled", () => {
    const install = $("#installBtn");
    if (install) install.hidden = true;
    showToast("FraudGuard installed as an app.", "ok");
  });
}

/* ---------- Event wiring ---------- */

function bindEvents() {
  $("#authForm").addEventListener("submit", (event) => {
    event.preventDefault();
    const token = $("#tokenInput").value.trim();
    const errorEl = $("#authError");
    if (!token) {
      errorEl.textContent = "Paste a bearer token to continue.";
      errorEl.hidden = false;
      return;
    }
    try {
      const principal = decodeJwt(token);
      state.token = token;
      state.principal = principal;
      window.localStorage.setItem(TOKEN_KEY, token);
      errorEl.hidden = true;
      enterConsole();
    } catch (error) {
      errorEl.textContent = error.message || "Token is invalid.";
      errorEl.hidden = false;
    }
  });

  $("#signOutBtn").addEventListener("click", () => signOut());

  $$(".nav-item").forEach((button) => {
    button.addEventListener("click", () => showView(button.dataset.view));
  });

  $("#transactionForm").addEventListener("submit", handleTransactionSubmit);
  $("#transactionForm").addEventListener("reset", () => {
    window.setTimeout(() => {
      fillTransactionSample();
      $("#submitError").hidden = true;
    }, 0);
  });
  $("#fillSampleBtn").addEventListener("click", fillTransactionSample);

  $("#refreshCasesBtn").addEventListener("click", () => loadCases());
  $("#caseFilters").addEventListener("click", (event) => {
    const chip = event.target.closest("[data-filter]");
    if (!chip) return;
    state.caseFilter = chip.dataset.filter;
    renderCaseFilters();
    renderCaseLedger();
  });

  $("#backToCasesBtn").addEventListener("click", () => {
    state.activeCaseId = null;
    showView("cases");
  });

  $("#lookupForm").addEventListener("submit", handleLookup);

  document.addEventListener("click", (event) => {
    const openCase = event.target.closest("[data-open-case]");
    if (openCase) {
      event.preventDefault();
      const caseId = openCase.dataset.openCase;
      state.activeCaseId = caseId;
      showView("case");
      return;
    }
    const openView = event.target.closest("[data-open-view]");
    if (openView) {
      event.preventDefault();
      showView(openView.dataset.openView);
      return;
    }
    const refreshPredictionBtn = event.target.closest("[data-refresh-prediction]");
    if (refreshPredictionBtn) {
      refreshPrediction(refreshPredictionBtn.dataset.refreshPrediction, { attempts: 4, delay: 1000 });
      return;
    }
    if (event.target.closest("#refreshCaseBtn") && state.activeCaseId) {
      loadCase(state.activeCaseId);
      return;
    }
    if (event.target.closest("#emptyRefreshCases") || event.target.closest("#retryCases")) {
      loadCases();
    }
  });

  window.addEventListener("online", updateOnlineState);
  window.addEventListener("offline", updateOnlineState);
}

function init() {
  bindEvents();
  setupPwa();
  initAuth();
  updateOnlineState();
  state.healthTimer = window.setInterval(checkHealth, 30000);
  const form = $("#transactionForm");
  if (form) fillTransactionSample();
  renderSubmitResult();
}

init();
