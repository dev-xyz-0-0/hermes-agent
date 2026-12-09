// Phase 7.2C — dashboard bootstrap: namespace selection, tab routing, theme,
// and event wiring. Owns the only piece of state shared across tabs; each
// tab module keeps its own pagination/filter state internally.
//
// No inline event handler attributes exist anywhere in index.html — every
// listener is wired here (or inside a tab module) via addEventListener.

import { api } from "./api.js";
import { el, clearChildren, closeFactModal } from "./utils.js";
import { destroyAllCharts } from "./charts.js";
import { loadDashboard } from "./dashboard.js";
import { loadFacts, resetFactsState, setFactCategory, cancelPendingFactsRequest } from "./facts.js";
import { loadEntities, clearGraph, clearEntityGrid, fitGraph } from "./entities.js";
import { runSearch, cancelPendingSearch } from "./search.js";
import { loadTimeline } from "./timeline.js";

const state = {
  namespace: null,
  activeTab: "dashboard",
  theme: safeLocalStorageGet("hermes-viewer-theme") || "dark",
  lastSearch: null,
};

let tabAbort = null;

function safeLocalStorageGet(key) {
  try {
    return window.localStorage.getItem(key);
  } catch (_err) {
    return null;
  }
}

function safeLocalStorageSet(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch (_err) {
    // Private browsing / blocked storage — theme just won't persist.
  }
}

function setTheme(theme) {
  state.theme = theme;
  document.documentElement.setAttribute("data-theme", theme);
  const toggle = document.getElementById("themeToggle");
  if (toggle) toggle.textContent = theme === "dark" ? "🌙" : "☀️";
  safeLocalStorageSet("hermes-viewer-theme", theme);
}

function setMutationMode() {
  // Source of truth: the data-allow-mutations attribute the server renders on
  // the root <html> element. An inline <script> setting
  // window.HERMES_VIEWER_ALLOW_MUTATIONS would be blocked by the dashboard's
  // CSP (script-src 'self', no unsafe-inline), which is the bug this phase
  // fixes. Missing/unexpected attribute values default to read-only.
  const enabled = document.documentElement.dataset.allowMutations === "true";
  window.HERMES_VIEWER_ALLOW_MUTATIONS = enabled;
  const indicator = document.getElementById("mutationMode");
  if (!indicator) return;
  indicator.hidden = false;
  if (enabled) {
    indicator.textContent = "Mutation enabled";
    indicator.className = "mutation-mode mutation-enabled";
  } else {
    indicator.textContent = "Read-only";
    indicator.className = "mutation-mode mutation-disabled";
  }
}

async function loadNamespaces() {
  const select = document.getElementById("namespaceSelect");
  const data = await api.namespaces();
  clearChildren(select);
  if (!data.namespaces.length) {
    select.appendChild(el("option", { value: "", text: "(no namespaces yet)" }));
    setStatus("No namespaces found in this database.", "err");
    return null;
  }
  for (const entry of data.namespaces) {
    const label = entry.namespace === "" ? "(unscoped)" : entry.namespace;
    select.appendChild(el("option", { value: entry.namespace, text: `${label} — ${entry.total} fact(s)` }));
  }
  const first = data.namespaces[0].namespace;
  select.value = first;
  setStatus("ok", "ok");
  return first;
}

function setStatus(text, kind) {
  const dot = document.getElementById("statusDot");
  const label = document.getElementById("statusText");
  if (dot) dot.className = `status-dot ${kind}`;
  if (label) label.textContent = text;
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab").forEach((tabEl) => tabEl.classList.toggle("active", tabEl.dataset.tab === tab));
  document.querySelectorAll(".tab-content").forEach((panel) => panel.classList.toggle("active", panel.id === `tab-${tab}`));
  loadActiveTab();
}

async function loadActiveTab() {
  if (state.namespace === null) return;
  if (tabAbort) tabAbort.abort();
  tabAbort = new AbortController();
  const { signal } = tabAbort;
  const ns = state.namespace;
  try {
    if (state.activeTab === "dashboard") {
      await loadDashboard(ns, { signal });
    } else if (state.activeTab === "facts") {
      resetFactsState(ns);
      await loadFacts({ signal });
    } else if (state.activeTab === "entities") {
      clearGraph();
      await loadEntities(ns, { signal });
    } else if (state.activeTab === "timeline") {
      await loadTimeline(ns, { signal });
    }
    // The "search" tab loads on demand when the user submits a query —
    // nothing to prefetch when switching to it.
  } catch (err) {
    if (err && err.name === "AbortError") return;
    console.error(`Failed to load the "${state.activeTab}" tab`, err);
  }
}

// Switching namespaces must immediately drop every previously rendered
// view — not just the active tab's. A stale fact list, chart, graph, or
// search result from the old namespace must never linger, including in a
// tab that isn't currently visible (Phase 7.2D finding: a hidden tab's
// DOM was left showing the previous namespace's content, un-refreshed,
// until the user revisited it). This cancels every per-module request
// each tab module can have in flight — not just the one covered by
// `tabAbort` below — since facts.js/entities.js/search.js each make their
// own AbortController for requests `loadActiveTab` doesn't directly await
// (pagination clicks, the auto-selected entity graph, an on-demand
// search), and those are otherwise free to resolve and repopulate the DOM
// after this clear.
function clearAllTabPanels() {
  cancelPendingFactsRequest();
  cancelPendingSearch();
  destroyAllCharts();
  clearGraph(); // also cancels entities.js's own pending graph request
  clearEntityGrid();

  const statsRow = document.getElementById("statsRow");
  if (statsRow) clearChildren(statsRow);
  const recentFacts = document.getElementById("recentFacts");
  if (recentFacts) clearChildren(recentFacts);

  const factsBody = document.getElementById("factsBody");
  if (factsBody) clearChildren(factsBody);
  const factsPagination = document.getElementById("factsPagination");
  if (factsPagination) clearChildren(factsPagination);
  const factCategory = document.getElementById("factCategory");
  if (factCategory) factCategory.value = "";

  const searchResults = document.getElementById("searchResults");
  if (searchResults) clearChildren(searchResults);
  const searchNotice = document.getElementById("searchModeNotice");
  if (searchNotice) searchNotice.textContent = "";

  const timelineNotice = document.getElementById("timelineBasisNotice");
  if (timelineNotice) timelineNotice.textContent = "";
}

async function onNamespaceChange(event) {
  if (tabAbort) tabAbort.abort();
  state.namespace = event.target.value;
  // Close any open fact modal so a stale fact ID/namespace cannot be
  // removed after a namespace switch (Phase 7.3C).
  closeFactModal();
  clearAllTabPanels();
  await loadActiveTab();
}

function wireEvents() {
  document.getElementById("namespaceSelect").addEventListener("change", onNamespaceChange);
  document.getElementById("themeToggle").addEventListener("click", () => setTheme(state.theme === "dark" ? "light" : "dark"));
  document.querySelectorAll(".tab").forEach((tabEl) => tabEl.addEventListener("click", () => switchTab(tabEl.dataset.tab)));
  document.getElementById("modalClose").addEventListener("click", closeFactModal);

  // Phase 7.3B/C — Remove Fact button in the detail modal.
  // The button is dynamically created by openFactModal() in utils.js, so it
  // does not exist when wireEvents() runs. Use event delegation on the
  // permanent #modalOverlay container instead, with closest() to identify the
  // button no matter when the modal is opened or reopened. A single listener
  // is registered here (not per open/close), so there are no duplicate
  // listeners and no risk of double-firing.
  document.getElementById("modalOverlay").addEventListener("click", async (event) => {
    const removeBtn = event.target.closest("#modalRemoveFact");
    if (removeBtn) {
      event.preventDefault();
      event.stopPropagation();
      const factId = removeBtn.dataset.factId;
      const ns = state.namespace;
      if (!ns || !factId) return;
      const contentEl = document.querySelector("#modalBody p:first-child");
      const content = contentEl ? contentEl.textContent : "";
      if (!confirm(`Remove fact #${factId}?\n\n${content}`)) return;

      try {
        removeBtn.disabled = true;
        await api.removeFact(ns, factId);
        closeFactModal();
        if (state.activeTab === "facts") {
          await loadFacts();
        } else if (state.activeTab === "dashboard") {
          await loadDashboard(ns);
        } else if (state.activeTab === "search" && state.lastSearch) {
          await runSearch(ns, state.lastSearch);
        }
        window.dispatchEvent(
          new CustomEvent("hermes-viewer:fact-removed", {
            detail: { namespace: ns, fact_id: factId },
          }),
        );
      } catch (err) {
        removeBtn.disabled = false;
        alert(`Failed to remove fact #${factId}: ${err && err.message ? err.message : err}`);
      }
      return;
    }
    if (event.target.id === "modalOverlay") closeFactModal();
  });

  const categorySelect = document.getElementById("factCategory");
  if (categorySelect) categorySelect.addEventListener("change", (event) => setFactCategory(event.target.value));

  document.getElementById("searchForm").addEventListener("submit", (event) => {
    event.preventDefault();
    const q = document.getElementById("searchInput").value.trim();
    const mode = document.getElementById("searchMode").value;
    state.lastSearch = { q, mode };
    runSearch(state.namespace, { q, mode });
  });

  const fitButton = document.getElementById("graphFitButton");
  if (fitButton) fitButton.addEventListener("click", fitGraph);
}

async function init() {
  setTheme(state.theme);
  setMutationMode();
  wireEvents();

  // Phase 7.3B — cross-tab refresh when a fact is removed from another tab
  // (e.g. the Facts table trash button already refreshed the facts table;
  // here we refresh the dashboard stats and search results). The Facts tab
  // is intentionally skipped — facts.js already re-rendered its table.
  window.addEventListener("hermes-viewer:fact-removed", async (event) => {
    const { namespace } = event.detail || {};
    if (!namespace || namespace !== state.namespace) return;
    if (state.activeTab === "dashboard") {
      await loadDashboard(namespace);
    } else if (state.activeTab === "search" && state.lastSearch) {
      await runSearch(namespace, state.lastSearch);
    }
  });

  try {
    const first = await loadNamespaces();
    if (first !== null) {
      state.namespace = first;
      await loadActiveTab();
    }
  } catch (err) {
    console.error("Failed to initialize the dashboard", err);
    setStatus(`Error: ${err && err.message ? err.message : "failed to load"}`, "err");
  }
}

init();
