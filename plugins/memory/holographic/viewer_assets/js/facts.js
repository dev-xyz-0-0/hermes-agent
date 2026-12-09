// Phase 7.2C — Facts explorer tab: server-side paginated listing with an
// optional category filter (both enforced by GET /api/facts?ns=... —
// nothing here loads more than one page's worth of rows).

import { api } from "./api.js";
import { el, clearChildren, truncate, formatScore, openFactModal } from "./utils.js";

const state = { ns: null, offset: 0, limit: 25, category: "" };
let currentAbort = null;
let removalInProgress = false;
// Source of truth: the data-allow-mutations attribute the server renders on
// the root <html> element (see viewer.py). Reading it here at module scope is
// safe because <script type="module"> is the last element in <body>, so the
// <html> element is already parsed. This must NOT read
// window.HERMES_VIEWER_ALLOW_MUTATIONS: ES modules import before app.js's own
// body runs, so the global would still be undefined here and trash buttons
// would never appear.
const allowMutations = document.documentElement.dataset.allowMutations === "true";

function setRemovalLoading(loading) {
  removalInProgress = loading;
  for (const btn of document.querySelectorAll(".fact-trash")) {
    btn.disabled = loading;
  }
  const modalBtn = document.getElementById("modalRemoveFact");
  if (modalBtn) modalBtn.disabled = loading;
}

export function resetFactsState(ns) {
  state.ns = ns;
  state.offset = 0;
  state.category = "";
  const categorySelect = document.getElementById("factCategory");
  if (categorySelect) categorySelect.value = "";
}

// A pagination click calls loadFacts() with no external signal, so it
// makes its own AbortController (below) — independent of app.js's
// tab-level AbortController. If the namespace changes while that request
// is still in flight (e.g. the user clicked "next" then switched
// namespaces before it resolved), only this cancels it; app.js's own
// AbortController never sees it. Must be called on every namespace
// switch, regardless of which tab is active, or a stale page of facts
// can still land after the DOM was cleared.
export function cancelPendingFactsRequest() {
  if (currentAbort) {
    currentAbort.abort();
    currentAbort = null;
  }
}

export async function loadFacts({ signal } = {}) {
  if (currentAbort) currentAbort.abort();
  currentAbort = signal ? null : new AbortController();
  const useSignal = signal || currentAbort.signal;
  const data = await api.facts(
    state.ns,
    { limit: state.limit, offset: state.offset, category: state.category || undefined },
    { signal: useSignal },
  );
  renderFactsTable(data.facts || []);
  renderPagination(data.pagination);
  return data;
}

function renderFactsTable(facts) {
  const tbody = document.getElementById("factsBody");
  clearChildren(tbody);

  // Phase 7.3B — add the Action column header when mutation mode is on.
  if (allowMutations) {
    const table = tbody.closest("table");
    const headerRow = table.querySelector("thead tr");
    if (headerRow && !headerRow.querySelector("th.action-col")) {
      headerRow.appendChild(el("th", { className: "action-col", text: "Action" }));
    }
  }

  if (!facts.length) {
    const colspan = allowMutations ? "7" : "6";
    tbody.appendChild(el("tr", {}, [el("td", { colspan: String(colspan), className: "empty", text: "No facts match this filter." })]));
    return;
  }
  for (const fact of facts) {
    const cells = [
      el("td", { text: String(fact.fact_id) }),
      el("td", { text: truncate(fact.content, 120) }),
      el("td", { text: fact.category || "" }),
      el("td", { text: fact.status || "" }),
      el("td", { text: formatScore(fact.trust_score) }),
      el("td", { text: (fact.created_at || "").slice(0, 10) }),
    ];
    if (allowMutations) {
      const action = el("td", {}, []);
      const trash = el("button", {
        type: "button",
        title: `Remove fact #${fact.fact_id}`,
        "aria-label": `Remove fact #${fact.fact_id}`,
        text: "🗑️",
      });
      trash.className = "fact-trash";
      trash.addEventListener("click", (event) => {
        event.stopPropagation();
        removeFact(fact);
      });
      action.appendChild(trash);
      cells.push(action);
    }
    const row = el("tr", {}, cells);
    row.addEventListener("click", () => openFactModal(fact));
    tbody.appendChild(row);
  }
}

function renderPagination(pagination) {
  const container = document.getElementById("factsPagination");
  clearChildren(container);
  const { limit, offset, total, has_more } = pagination;

  const prev = el("button", { text: "« prev" });
  prev.disabled = offset === 0;
  prev.addEventListener("click", () => {
    state.offset = Math.max(0, offset - limit);
    loadFacts();
  });

  const info = el("span", {
    className: "page-info",
    text: total === 0 ? "0 of 0" : `${offset + 1}–${Math.min(offset + limit, total)} of ${total}`,
  });

  const next = el("button", { text: "next »" });
  next.disabled = !has_more;
  next.addEventListener("click", () => {
    state.offset = offset + limit;
    loadFacts();
  });

  container.appendChild(prev);
  container.appendChild(info);
  container.appendChild(next);
}

export function setFactCategory(category) {
  state.category = category;
  state.offset = 0;
  return loadFacts();
}

// ---------------------------------------------------------------------------
// Phase 7.3B — fact removal (only when --allow-mutations is enabled)
// ---------------------------------------------------------------------------

async function removeFact(fact) {
  if (!allowMutations) return;
  if (!confirm(`Remove fact #${fact.fact_id}?\n\n${truncate(fact.content || "(empty)", 200)}`)) return;

  setRemovalLoading(true);
  try {
    await api.removeFact(state.ns, fact.fact_id);
    // Refresh the current page of facts and the dashboard stats.
    await loadFacts();
    const event = new CustomEvent("hermes-viewer:fact-removed", {
      detail: { namespace: state.ns, fact_id: fact.fact_id },
    });
    window.dispatchEvent(event);
  } catch (err) {
    alert(`Failed to remove fact #${fact.fact_id}: ${err && err.message ? err.message : err}`);
  } finally {
    setRemovalLoading(false);
  }
}
