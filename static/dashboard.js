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
    $("k-held-n").textContent = k.held;
    $("k-touchless").textContent = k.touchless_pct == null ? "–" : `${k.touchless_pct}%`;
    $("k-dup").textContent = inr(k.duplicate_value_stopped);
    $("k-held").textContent = inr(k.held_value);
    $("k-speed").textContent = ms(k.avg_duration_ms);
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
    const COLS = 8;
    const rows = runs.flatMap((r) => {
      const isOpen = openIds.has(r.id);
      const detailId = `run-detail-${r.id}`;
      const toggle = el("button", {
        class: "btn btn-ghost btn-icon expand-btn", type: "button",
        "aria-expanded": String(isOpen), "aria-controls": detailId,
        "aria-label": `${isOpen ? "Hide" : "Show"} details for ${r.vendor_name || r.filename}`,
      }, icon("chevron"));
      const main = el("tr", { class: `run-row${isOpen ? " open" : ""}`, dataset: { id: r.id } },
        el("td", { class: "expand-cell" }, toggle),
        el("td", { "data-label": "Vendor" },
          el("a", { class: "row-link", href: `/runs/${r.id}`, text: r.vendor_name || r.filename }),
          el("div", { class: "cell-sub", text: when(r.created_at) })),
        el("td", { "data-label": "Invoice", class: "mono", text: r.invoice_number || "—" }),
        el("td", { "data-label": "PO", class: "mono", text: r.po_number || "—" }),
        el("td", { "data-label": "Amount", class: "r num", text: inr(r.total) }),
        el("td", { "data-label": "Decision" }, decisionPill(r.decision, r.status)),
        el("td", { "data-label": "Why", class: "truncate", title: r.headline || "", text: r.status === "running" ? "Processing…" : (r.headline || "—") }),
        el("td", { "data-label": "Time", class: "r num muted", text: ms(r.duration_ms) }),
      );
      const detail = el("tr", { class: "detail-row", id: detailId, hidden: !isOpen },
        el("td", { colspan: COLS }, isOpen ? runDetail(r) : null));
      const flip = () => {
        const nowOpen = !openIds.has(r.id);
        if (nowOpen) openIds.add(r.id); else openIds.delete(r.id);
        main.classList.toggle("open", nowOpen);
        toggle.setAttribute("aria-expanded", String(nowOpen));
        toggle.setAttribute("aria-label", `${nowOpen ? "Hide" : "Show"} details for ${r.vendor_name || r.filename}`);
        detail.hidden = !nowOpen;
        detail.firstChild.replaceChildren(...(nowOpen ? [runDetail(r)] : []));
      };
      toggle.addEventListener("click", (e) => { e.stopPropagation(); flip(); });
      // Clicking anywhere on the row expands it; links keep their normal behaviour (incl. Ctrl/middle-click).
      main.addEventListener("click", (e) => { if (!e.target.closest("a, button")) flip(); });
      return [main, detail];
    });
    body.replaceChildren(el("div", { class: "table-wrap" }, el("table", { class: "runs-table" },
      el("thead", {}, el("tr", {},
        el("th", { scope: "col", class: "expand-cell" }, el("span", { class: "visually-hidden", text: "Details" })),
        el("th", { scope: "col", text: "Vendor" }), el("th", { scope: "col", text: "Invoice" }), el("th", { scope: "col", text: "PO" }),
        el("th", { scope: "col", class: "r", text: "Amount" }), el("th", { scope: "col", text: "Decision" }),
        el("th", { scope: "col", text: "Why" }), el("th", { scope: "col", class: "r", text: "Time" }))),
      el("tbody", {}, rows))));
  }

  // ---------------------------------------------------------------- expanded run details
  const openIds = new Set();  // survives the auto-refresh while runs are processing
  const SEVERITY = { reject: ["failed", "Reject"], hold: ["warning", "Hold"], info: ["neutral", "Note"] };
  const SUMMARY = {
    APPROVE: "Approved: every check passed, so the invoice was posted to the ledger and the PO balance updated.",
    HOLD: "On hold: a person needs to review the issue(s) below before this invoice can be paid.",
    REJECT: "Rejected: this invoice must not be paid. The blocking reason is listed first.",
  };
  const PASSED_CHECKS = [
    "All required fields present; line items, tax and total add up",
    "Vendor is in the approved vendor master",
    "Matched to an open purchase order",
    "Amount fits the remaining PO balance; prices and tax rate match",
    "No duplicate of an invoice already paid",
  ];

  function runDetail(r) {
    if (r.status === "running") {
      return el("div", { class: "run-detail" }, el("p", { class: "muted", text: "Still processing… details appear when the run finishes." }));
    }
    const reasons = r.reasons || [];
    const blocking = reasons.filter((x) => x.severity !== "info");
    const notes = reasons.filter((x) => x.severity === "info");
    const reasonItem = (x) => {
      const [cls, label] = SEVERITY[x.severity] || ["neutral", x.severity];
      return el("li", {}, el("span", { class: `pill pill-${cls}`, text: label }),
        el("span", {}, el("code", { translate: "no", text: x.rule }), x.message));
    };
    const facts = el("dl", { class: "kv" },
      el("dt", { text: "Invoice date" }), el("dd", { text: IA.day(r.invoice_date) }),
      el("dt", { text: "Purchase order" }), el("dd", { class: "mono", text: r.po_number || "—" }),
      el("dt", { text: "Amount" }), el("dd", { class: "num", text: inr(r.total) }),
      el("dt", { text: "Document" }), el("dd", { class: "mono", text: r.filename }),
      el("dt", { text: "Read by" }), el("dd", { text: r.extractor || "—" }),
      el("dt", { text: "Processed in" }), el("dd", { text: ms(r.duration_ms) }),
    );
    return el("div", { class: "run-detail", dataset: { decision: r.decision || "" } },
      el("div", { class: "run-detail-main" },
        el("p", { class: "run-detail-summary" }, decisionPill(r.decision, r.status), " ", SUMMARY[r.decision] || ""),
        el("p", { class: "run-detail-headline", text: r.headline || "" }),
        r.next_action ? el("p", {}, el("strong", { text: "Next step: " }), r.next_action) : null,
        blocking.length ? el("div", {}, el("h3", { text: r.decision === "REJECT" ? "Why it was rejected" : "Issues to review" }),
          el("ul", { class: "reasons" }, blocking.map(reasonItem))) : null,
        r.decision === "APPROVE" ? el("div", {}, el("h3", { text: "Checks passed" }),
          el("ul", { class: "checks" }, PASSED_CHECKS.map((c) => el("li", {}, icon("check"), c)))) : null,
        notes.length ? el("div", {}, el("h3", { text: "Notes" }), el("ul", { class: "reasons" }, notes.map(reasonItem))) : null,
      ),
      el("div", { class: "run-detail-side" },
        facts,
        el("a", { class: "btn", href: `/runs/${r.id}` }, "Replay all 8 checks"),
      ),
    );
  }
})();
