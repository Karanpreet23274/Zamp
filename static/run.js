// Run page: start runs (upload / demo sample) and render the live stage timeline + decision.
"use strict";

(() => {
  const { el, icon, api, inr, when, day, ms, toast } = IA;
  const $ = (id) => document.getElementById(id);
  const STATUS_ICON = { passed: "check", warning: "alert", failed: "x", skipped: "skip", pending: "dot" };
  const STATUS_LABEL = { passed: "Passed", warning: "Needs review", failed: "Failed", skipped: "Skipped", running: "Running" };
  const DECISION_TEXT = { APPROVE: "Approved", HOLD: "On hold for review", REJECT: "Rejected" };
  const EXPECT_WORD = { APPROVE: "Approve", HOLD: "Hold", REJECT: "Reject" };
  let maxMb = 10;
  let busy = false;
  let currentSource = null;
  let currentRunId = null;

  // ------------------------------------------------------------------ boot
  document.addEventListener("DOMContentLoaded", async () => {
    setupUpload();
    loadSamples();
    IA.config().then((c) => {
      if (c.max_upload_mb) { maxMb = c.max_upload_mb; $("max-mb").textContent = String(maxMb); }
      const b = $("extractor-badge");  // optional: the sidebar already shows the AI reader
      if (b && c.extractor) {
        const names = { claude: "Read by Claude", gemini: "Read by Gemini", mock: "Offline mock reader (demo files only)" };
        const parts = [el("span", {}, el("span", { class: "dot", "aria-hidden": "true" }), names[c.extractor] || "Read by AI")];
        if (c.tolerance) parts.push(el("span", { text: `Tolerance ${c.tolerance.replace(", whichever is lower", "")}` }));
        b.replaceChildren(...parts);
        b.hidden = false;
      }
    });
    const m = location.pathname.match(/^\/runs\/([0-9a-f-]{36})$/);
    if (m) openRun(m[1]);
    window.addEventListener("popstate", () => {
      const mm = location.pathname.match(/^\/runs\/([0-9a-f-]{36})$/);
      if (mm) openRun(mm[1]); else resetView();
    });
  });

  // ------------------------------------------------------------------ samples
  async function loadSamples() {
    const list = $("samples");
    try {
      const samples = await api("/api/samples");
      if (!samples.length) {
        list.replaceChildren(el("li", { class: "muted small", text: "No demo invoices are bundled with this deployment." }));
        return;
      }
      list.replaceChildren(...samples.map((s, i) => el("li", {},
        el("button", { class: "sample-btn", type: "button", "data-sample": s.id, onclick: () => runSample(s) },
          el("span", { class: "n", "aria-hidden": "true", text: String(i + 1).padStart(2, "0") }),
          el("span", { class: "t", text: s.title }),
          el("span", { class: `exp tag tag-${s.expected}`, title: "Expected result", text: EXPECT_WORD[s.expected] || s.expected }),
          el("span", { class: "s", text: s.scenario.replace(/^Edge: /, "") }),
        ))));
    } catch (e) {
      list.replaceChildren(el("li", { class: "alert alert-error", text: `Couldn't load demo invoices. ${e.message}` }));
    }
  }

  function setBusy(v) {
    busy = v;
    document.querySelectorAll(".sample-btn").forEach((b) => { b.disabled = v; });
    $("file-input").disabled = v;
  }

  async function runSample(sample) {
    if (busy) return;
    setBusy(true);
    try {
      const { run_id } = await api("/api/runs/sample", { method: "POST", json: { sample_id: sample.id } });
      navigateToRun(run_id);
    } catch (e) {
      setBusy(false);
      toast(e.message, "error");
    }
  }

  // ------------------------------------------------------------------ upload
  function setupUpload() {
    const zone = $("dropzone");
    const input = $("file-input");
    input.addEventListener("change", () => { if (input.files[0]) upload(input.files[0]); input.value = ""; });
    ["dragenter", "dragover"].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.add("drag"); }));
    ["dragleave", "drop"].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.remove("drag"); }));
    zone.addEventListener("drop", (e) => { const f = e.dataTransfer?.files?.[0]; if (f) upload(f); });
  }

  function showUploadError(msg) {
    const box = $("upload-error");
    box.textContent = msg || "";
    box.hidden = !msg;
  }

  async function upload(file) {
    if (busy) return;
    showUploadError("");
    const okType = /\.(pdf|png|jpe?g)$/i.test(file.name);
    if (!okType) return showUploadError("Unsupported file. Upload a PDF, PNG or JPG invoice.");
    if (file.size > maxMb * 1024 * 1024) return showUploadError(`File is larger than ${maxMb} MB. Compress it or upload a smaller scan.`);
    if (file.size === 0) return showUploadError("The file is empty. Choose a different file.");
    setBusy(true);
    const form = new FormData();
    form.append("file", file);
    try {
      const { run_id } = await api("/api/runs/upload", { method: "POST", form });
      toast(`Uploaded ${file.name}. Processing has started.`, "success", 3000);
      navigateToRun(run_id);
    } catch (e) {
      setBusy(false);
      showUploadError(e.message);
    }
  }

  // ------------------------------------------------------------------ run view
  function navigateToRun(id) {
    history.pushState({}, "", `/runs/${id}`);
    openRun(id).then(() => {
      // Single-column layout: bring the live panel into view so the stages are visible as they run.
      if (window.matchMedia("(max-width: 1180px)").matches) {
        const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        document.getElementById("live-title").closest(".card").scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
      }
    });
  }

  function resetView() {
    if (currentSource) currentSource.close();
    currentRunId = null;
    $("timeline").hidden = true;
    $("run-empty").hidden = false;
    $("decision").replaceChildren();
    $("run-meta").replaceChildren();
    $("run-actions").hidden = true;
    $("run-error").hidden = true;
    document.title = "New Run · Invoice Agent";
    setBusy(false);
  }

  async function openRun(id) {
    if (currentSource) currentSource.close();
    currentRunId = id;
    $("run-error").hidden = true;
    $("decision").replaceChildren();
    $("run-actions").hidden = true;
    let data;
    try {
      data = await api(`/api/runs/${id}`);
    } catch (e) {
      setBusy(false);
      $("run-empty").hidden = false;
      $("timeline").hidden = true;
      $("run-error").textContent = `${e.message} Pick another run from the dashboard.`;
      $("run-error").hidden = false;
      return;
    }
    const run = data.run;
    document.title = `${run.vendor_name || run.filename} · Run · Invoice Agent`;
    renderMeta(run);
    buildTimeline(data.stages);
    $("run-empty").hidden = true;
    if (run.status === "running") setBusy(true);
    stream(id);
  }

  function renderMeta(run) {
    const parts = [
      el("span", { class: "mono", translate: "no", text: run.filename }),
      el("span", { text: when(run.created_at) }),
    ];
    if (run.extractor) parts.push(el("span", { class: "badge", text: run.extractor === "mock" ? "mock reader" : run.extractor }));
    $("run-meta").replaceChildren(...parts);
  }

  function buildTimeline(stages) {
    const tl = $("timeline");
    tl.replaceChildren(...stages.map((s, i) => el("li", { class: "step", id: `step-${s.stage}`, dataset: { status: "pending" } },
      el("div", { class: "step-icon" }, icon("dot")),
      el("div", { class: "step-main" },
        el("div", { class: "step-title" }, el("span", { text: s.title }), el("span", { class: "time" })),
        el("div", { class: "step-msg", text: "Waiting…" }),
      ))));
    tl.hidden = false;
  }

  function stream(id) {
    let done = false;
    const src = new EventSource(`/api/runs/${id}/stream`);
    currentSource = src;
    src.onmessage = (msg) => {
      if (id !== currentRunId) return src.close();
      let ev;
      try { ev = JSON.parse(msg.data); } catch { return; }
      if (ev.type === "stage") updateStep(ev);
      if (ev.type === "done") { done = true; src.close(); finish(ev.run); }
    };
    src.onerror = () => {
      if (done) return;
      src.close();
      // Stream dropped (network / proxy). Fall back to polling the stored result.
      pollUntilDone(id);
    };
  }

  async function pollUntilDone(id, tries = 0) {
    if (id !== currentRunId) return;
    try {
      const data = await api(`/api/runs/${id}`);
      data.events.forEach(updateStep);
      if (data.run.status !== "running") return finish(data.run);
    } catch { /* retry below */ }
    if (tries > 90) {
      setBusy(false);
      $("run-error").textContent = "Lost connection to this run. Refresh the page to see the latest status.";
      $("run-error").hidden = false;
      return;
    }
    setTimeout(() => pollUntilDone(id, tries + 1), 2000);
  }

  function updateStep(ev) {
    const li = $(`step-${ev.stage}`);
    if (!li) return;
    li.dataset.status = ev.status;
    const iconBox = li.querySelector(".step-icon");
    iconBox.replaceChildren(ev.status === "running" ? el("span", { class: "spinner", "aria-hidden": "true" }) : icon(STATUS_ICON[ev.status] || "dot"));
    const title = li.querySelector(".step-title");
    title.querySelector(".pill")?.remove();
    if (ev.status !== "running") title.insertBefore(el("span", { class: `pill pill-${ev.status}`, text: STATUS_LABEL[ev.status] || ev.status }), title.querySelector(".time"));
    li.querySelector(".time").textContent = ev.status === "running" ? "" : ms(ev.duration_ms);
    li.querySelector(".step-msg").textContent = ev.message;
    li.querySelector("details")?.remove();
    const body = ev.status === "running" ? null : renderDetail(ev.stage, ev.detail || {});
    if (body) li.querySelector(".step-main").append(el("details", {}, el("summary", { text: "Details" }), el("div", { class: "detail-box" }, body)));
  }

  async function finish(run) {
    setBusy(false);
    renderMeta(run);
    renderDecision(run);
    document.title = `${IA.DECISION_LABEL[run.decision] || "Run"}: ${run.vendor_name || run.filename} · Invoice Agent`;
    const actions = $("run-actions");
    const children = [
      el("a", { class: "btn", href: "/dashboard", text: "View all runs" }),
      el("a", { class: "btn btn-primary", href: "/", text: "Process another invoice" }),
    ];
    try {
      const me = await api("/api/auth/me");
      if (me.admin) children.unshift(el("button", { class: "btn btn-danger", type: "button", onclick: () => deleteRun(run.id, me.csrf) }, icon("trash"), "Delete run"));
    } catch { /* not admin */ }
    actions.replaceChildren(...children);
    actions.hidden = false;
  }

  async function deleteRun(id, csrf) {
    if (!confirm("Delete this run from history? This can't be undone. (Ledger postings are kept.)")) return;
    try {
      await api(`/api/admin/runs/${id}`, { method: "DELETE", headers: { "X-CSRF-Token": csrf } });
      toast("Run deleted.", "success");
      location.href = "/dashboard";
    } catch (e) { toast(e.message, "error"); }
  }

  function renderDecision(run) {
    if (!run.decision) return;
    const reasons = (run.reasons || []).map((r) => el("li", {},
      el("span", { class: `pill pill-${r.severity === "reject" ? "failed" : r.severity === "hold" ? "warning" : "neutral"}`, text: r.severity === "info" ? "Note" : r.severity === "hold" ? "Hold" : "Reject" }),
      el("span", {}, el("code", { translate: "no", text: r.rule }), r.message)));
    $("decision").replaceChildren(el("div", { class: "decision", dataset: { decision: run.decision } },
      el("div", { class: "decision-top" },
        el("span", { class: "decision-label", text: DECISION_TEXT[run.decision] || run.decision }),
        run.total ? el("span", { class: "num", text: inr(run.total) }) : null,
        run.duration_ms ? el("span", { class: "muted", text: `decided in ${ms(run.duration_ms)}` }) : null,
      ),
      el("p", { class: "decision-headline", text: run.headline }),
      run.next_action ? el("p", { class: "decision-next" }, el("strong", { text: "Next step: " }), run.next_action) : null,
      reasons.length ? el("ul", { class: "reasons" }, reasons) : null,
    ));
  }

  // ------------------------------------------------------------------ stage detail renderers
  function kv(pairs) {
    const dl = el("dl", { class: "kv" });
    for (const [k, v] of pairs) {
      if (v === undefined) continue;
      dl.append(el("dt", { text: k }), el("dd", {}, v instanceof Node ? v : (v === null || v === "" ? "—" : String(v))));
    }
    return dl;
  }
  const conf = (v) => el("span", { class: `conf ${v >= 0.8 ? "hi" : "lo"}`, title: "Extraction confidence", text: `${Math.round((v || 0) * 100)}%` });
  function table(headers, rows, rightCols = []) {
    return el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, headers.map((h, i) => el("th", { class: rightCols.includes(i) ? "r" : null, scope: "col", text: h })))),
      el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el("td", { class: rightCols.includes(i) ? "r num" : null }, c ?? "—"))))),
    ));
  }
  function findingsList(findings) {
    if (!findings || !findings.length) return null;
    return el("ul", { class: "reasons" }, findings.map((f) => el("li", {},
      el("span", { class: `pill pill-${f.severity === "reject" ? "failed" : f.severity === "hold" ? "warning" : "neutral"}`, text: { reject: "Reject", hold: "Hold", info: "Note" }[f.severity] || f.severity }),
      el("span", {}, el("code", { text: f.rule }), f.message))));
  }

  function renderDetail(stage, d) {
    if (!d || !Object.keys(d).length) return null;
    if (stage === "intake") {
      const kinds = { text_pdf: "Digital PDF", scanned_pdf: "Scanned PDF", image: "Image" };
      return kv([["Type", kinds[d.file_kind] || d.file_kind], ["Pages", d.pages], ["Size", `${Math.round(d.bytes / 1024)} KB`], ["SHA-256", el("span", { class: "mono", text: d.sha256 })]]);
    }
    if (stage === "extract" && d.extraction) {
      const x = d.extraction, c = x.confidence || {};
      const withConf = (v, k) => el("span", {}, v ?? "—", " ", c[k] !== undefined ? conf(c[k]) : "");
      return el("div", { class: "stack" },
        kv([["Vendor", withConf(x.vendor_name, "vendor_name")], ["GSTIN", x.vendor_gstin], ["Invoice no.", withConf(x.invoice_number, "invoice_number")],
          ["Invoice date", withConf(x.invoice_date ? day(x.invoice_date) : null, "invoice_date")], ["PO reference", withConf(x.po_reference || "Not printed", "po_reference")],
          ["Subtotal", inr(x.subtotal)], ["Tax", x.tax_amount != null ? `${inr(x.tax_amount)}${x.tax_rate_percent ? ` (${x.tax_rate_percent}%)` : ""}` : "—"],
          ["Total", withConf(inr(x.total), "total")], ["Tax-inclusive prices", x.prices_include_tax ? "Yes" : "No"],
          ["Model", d.model], ["Notes", x.notes]]),
        x.line_items?.length ? table(["Description", "Qty", "Unit price", "Amount"],
          x.line_items.map((l) => [l.description, l.quantity ?? "—", inr(l.unit_price), inr(l.amount)]), [1, 2, 3]) : null,
      );
    }
    if (stage === "validate") {
      return el("div", { class: "stack" },
        kv([["Net amount", inr(d.net_amount)], ["Tax", inr(d.tax_amount)], ["Total", inr(d.total)], ["Sum of lines", inr(d.lines_sum)]]),
        findingsList(d.findings));
    }
    if (stage === "vendor") {
      const v = d.vendor;
      return kv([["Match method", d.method], ["Score", d.score], ["Vendor", v ? `${v.name} (${v.vendor_id})` : "Not found"],
        ["Vendor status", v ? v.status : undefined], ["GSTIN on file", v ? v.gstin : undefined], ["Closest name", d.closest]]);
    }
    if (stage === "po") {
      return el("div", { class: "stack" },
        kv([["Method", d.method], ["Matched PO", d.po_number], ["Confidence", d.confidence !== undefined ? conf(d.confidence) : undefined]]),
        d.candidates?.length ? table(["Candidate PO", "Similarity"], d.candidates.map((c) => [c.po_number, conf(c.score)]), [1]) : null);
    }
    if (stage === "reconcile") {
      if (!d.po_net) return findingsList(d.findings);
      return el("div", { class: "stack" },
        table(["", "Amount"], [["PO net value", inr(d.po_net)], ["Already billed", inr(d.already_billed)], ["Remaining before this invoice", inr(d.remaining_before)],
          ["This invoice (net)", inr(d.invoice_net)], ["Allowed tolerance", inr(d.tolerance)], ["Remaining after", inr(d.remaining_after)],
          ...(d.effective_tax_rate ? [["Effective tax rate", `${d.effective_tax_rate}%`]] : [])], [1]),
        findingsList(d.findings));
    }
    if (stage === "duplicate") {
      return kv([["Posted invoices checked", d.checked_against], ["Normalised number", d.normalized ? el("span", { class: "mono", text: d.normalized }) : undefined],
        ["Match", d.match], ["Original run", d.matched_run_id ? el("a", { href: `/runs/${d.matched_run_id}`, text: "Open original run" }) : undefined]]);
    }
    if (stage === "decision") {
      return kv([["Decision", d.decision], ["Next step", d.next_action]]);
    }
    return null;
  }
})();
