// Dashboard: KPIs + filterable run history. Filter and search are kept in the URL.
"use strict";

(() => {
  const { el, icon, api, inr, when, ms, decisionPill } = IA;
  const $ = (id) => document.getElementById(id);
  let timer = null;
  let searchDebounce = null;

  function state() {
    const p = new URLSearchParams(location.search);
    return { decision: p.get("decision") || "", q: p.get("q") || "" };
  }
  function setState(next) {
    const p = new URLSearchParams();
    if (next.decision) p.set("decision", next.decision);
    if (next.q) p.set("q", next.q);
    history.replaceState({}, "", `/dashboard${p.toString() ? "?" + p : ""}`);
    load();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const s = state();
    $("q").value = s.q;
    document.querySelectorAll(".chip").forEach((c) => {
      c.addEventListener("click", () => setState({ ...state(), decision: c.dataset.filter }));
    });
    $("search-form").addEventListener("submit", (e) => { e.preventDefault(); setState({ ...state(), q: $("q").value.trim() }); });
    $("q").addEventListener("input", () => {
      clearTimeout(searchDebounce);
      searchDebounce = setTimeout(() => setState({ ...state(), q: $("q").value.trim() }), 300);
    });
    load();
  });

  async function load() {
    const s = state();
    document.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.filter === s.decision)));
    const p = new URLSearchParams();
    if (s.decision) p.set("decision", s.decision);
    if (s.q) p.set("q", s.q);
    let data;
    try {
      data = await api(`/api/runs?${p}`);
    } catch (e) {
      $("runs-body").replaceChildren(el("div", { class: "card-body" }, el("div", { class: "alert alert-error", role: "alert", text: `Couldn't load runs. ${e.message}` }),
        el("button", { class: "btn", type: "button", onclick: load }, icon("refresh"), "Try Again")));
      return;
    }
    const k = data.kpis;
    $("k-total").textContent = k.total;
    $("k-approved").textContent = k.approved;
    $("k-held").textContent = k.held;
    $("k-rejected").textContent = k.rejected;
    $("k-value").textContent = inr(k.approved_value);
    renderRuns(data.runs, s);
    clearTimeout(timer);
    if (data.runs.some((r) => r.status === "running")) timer = setTimeout(load, 2500);
  }

  function renderRuns(runs, s) {
    const body = $("runs-body");
    if (!runs.length) {
      const filtered = s.decision || s.q;
      body.replaceChildren(el("div", { class: "empty" },
        icon(filtered ? "search" : "inbox"),
        el("h3", { text: filtered ? "No runs match this filter" : "No runs yet" }),
        el("p", { text: filtered ? "Try a different filter or clear the search." : "Process your first invoice and it will show up here." }),
        filtered
          ? el("button", { class: "btn", type: "button", onclick: () => { $("q").value = ""; setState({ decision: "", q: "" }); }, text: "Clear Filters" })
          : el("a", { class: "btn btn-primary", href: "/", text: "Start a Run" })));
      return;
    }
    const rows = runs.map((r) => el("tr", {},
      el("td", { "data-label": "Vendor" },
        el("a", { class: "row-link", href: `/runs/${r.id}`, text: r.vendor_name || r.filename }),
        el("div", { class: "muted small", text: when(r.created_at) })),
      el("td", { "data-label": "Invoice", class: "mono", text: r.invoice_number || "—" }),
      el("td", { "data-label": "PO", class: "mono", text: r.po_number || "—" }),
      el("td", { "data-label": "Amount", class: "r num", text: inr(r.total) }),
      el("td", { "data-label": "Decision" }, decisionPill(r.decision, r.status)),
      el("td", { "data-label": "Why", class: "truncate", title: r.headline || "", text: r.status === "running" ? "Processing…" : (r.headline || "—") }),
      el("td", { "data-label": "Time", class: "r num muted", text: ms(r.duration_ms) }),
    ));
    body.replaceChildren(el("div", { class: "table-wrap" }, el("table", { class: "runs-table" },
      el("thead", {}, el("tr", {},
        el("th", { scope: "col", text: "Vendor" }), el("th", { scope: "col", text: "Invoice" }), el("th", { scope: "col", text: "PO" }),
        el("th", { scope: "col", class: "r", text: "Amount" }), el("th", { scope: "col", text: "Decision" }),
        el("th", { scope: "col", text: "Why" }), el("th", { scope: "col", class: "r", text: "Time" }))),
      el("tbody", {}, rows))));
  }
})();
