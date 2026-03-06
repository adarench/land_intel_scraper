const jurisdictionEl = document.getElementById("jurisdiction");
const questionEl = document.getElementById("question");
const askEl = document.getElementById("ask");
const answerEl = document.getElementById("answer");
const answerModeEl = document.getElementById("answer-mode");
const evidenceCountEl = document.getElementById("evidence-count");
const evidenceListEl = document.getElementById("evidence-list");
const metaEl = document.getElementById("meta");
const statusEl = document.getElementById("status");
const statsGridEl = document.getElementById("stats-grid");
const useLlmEl = document.getElementById("use-llm");

async function boot() {
  await Promise.all([loadJurisdictions(), loadStats()]);
  bindExamples();
}

async function loadJurisdictions() {
  const response = await fetch("/api/jurisdictions");
  const payload = await response.json();
  for (const item of payload.items) {
    const option = document.createElement("option");
    option.value = item.slug;
    option.textContent = `${item.name}${item.type ? ` (${item.type})` : ""}`;
    jurisdictionEl.appendChild(option);
  }
}

async function loadStats() {
  const response = await fetch("/api/stats");
  const payload = await response.json();
  statsGridEl.innerHTML = "";
  for (const [key, value] of Object.entries(payload)) {
    const node = document.createElement("div");
    node.className = "stat";
    node.innerHTML = `<strong>${value}</strong><span>${humanize(key)}</span>`;
    statsGridEl.appendChild(node);
  }
}

function bindExamples() {
  document.querySelectorAll(".example").forEach((button) => {
    button.addEventListener("click", () => {
      questionEl.value = button.dataset.question || "";
      questionEl.focus();
    });
  });
}

askEl.addEventListener("click", submitQuery);
questionEl.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
    submitQuery();
  }
});

async function submitQuery() {
  const question = questionEl.value.trim();
  if (!question) {
    statusEl.textContent = "Enter a question first.";
    return;
  }
  statusEl.textContent = "Searching evidence…";
  askEl.disabled = true;
  try {
    const response = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        jurisdiction_slug: jurisdictionEl.value || null,
        use_llm: useLlmEl.checked,
      }),
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Query failed");
    }
    renderResult(payload);
    statusEl.textContent = "Answer updated.";
  } catch (error) {
    statusEl.textContent = error.message;
  } finally {
    askEl.disabled = false;
  }
}

function renderResult(payload) {
  answerEl.textContent = payload.answer_markdown || "";
  answerModeEl.textContent = payload.answer_mode || "extractive";
  evidenceCountEl.textContent = String(payload.evidence.length);
  metaEl.innerHTML = [
    `<div><strong>Jurisdiction filter:</strong> ${payload.jurisdiction ? payload.jurisdiction.name : "Statewide"}</div>`,
    `<div><strong>Evidence count:</strong> ${payload.stats.evidence_count}</div>`,
    `<div><strong>Query terms:</strong> ${(payload.stats.terms || []).join(", ") || "none"}</div>`,
  ].join("");

  evidenceListEl.innerHTML = "";
  for (const item of payload.evidence) {
    const card = document.createElement("article");
    card.className = "evidence-card";
    card.innerHTML = `
      <div class="evidence-top">
        <div>
          <div class="evidence-title">${item.evidence_id} · ${escapeHtml(item.fact_label || item.entity_type)}</div>
          <div class="evidence-meta">${escapeHtml(item.jurisdiction)} · ${escapeHtml(item.document_title)}</div>
        </div>
        <div class="pill">${escapeHtml(item.entity_type)}</div>
      </div>
      <div class="evidence-meta">
        ${item.section_heading ? `<div><strong>Section:</strong> ${escapeHtml(item.section_heading)}</div>` : ""}
        ${item.citation_label ? `<div><strong>Citation:</strong> ${escapeHtml(item.citation_label)}</div>` : ""}
        ${item.fact_value ? `<div><strong>Value:</strong> ${escapeHtml(item.fact_value)}</div>` : ""}
        ${item.page_number ? `<div><strong>Page:</strong> ${item.page_number}</div>` : ""}
        <div><strong>Score:</strong> ${Number(item.score).toFixed(1)}</div>
      </div>
      <div class="evidence-quote">${escapeHtml(item.quote_text || "")}</div>
      ${item.source_url ? `<a class="evidence-link" href="${item.source_url}" target="_blank" rel="noreferrer">Open source</a>` : ""}
    `;
    evidenceListEl.appendChild(card);
  }
}

function humanize(value) {
  return value.replaceAll("_", " ");
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

boot();
