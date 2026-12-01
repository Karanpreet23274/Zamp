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
    $("onboard").replaceChildren();
    $("onboard").hidden = true;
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
    $("onboard").replaceChildren();
    $("onboard").hidden = true;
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
    let me = { admin: false };
    try {
      me = await api("/api/auth/me");
      if (me.admin) children.unshift(el("button", { class: "btn btn-danger", type: "button", onclick: () => deleteRun(run.id, me.csrf) }, icon("trash"), "Delete run"));
    } catch { /* not admin */ }
    actions.replaceChildren(...children);
    actions.hidden = false;
    let detail = null;
    try { detail = await api(`/api/runs/${run.id}`); } catch { /* panel below is optional */ }
    renderLineage(run, detail ? detail.audit : []);
    renderOnboardEntry(run, me, detail ? detail.can_onboard : false);
  }

  // ------------------------------------------------------------------ onboarding (human-confirmed)
  const AUDIT_TEXT = {
    "vendor.onboarded": (d) => `Added vendor ${d.vendor_id} (${d.name})`,
    "po.created": (d) => `Created purchase order ${d.po_number} for ${inr(d.net_amount)} net`,
  };

  function renderLineage(run, audit) {
    const parts = [];
    if (run.parent_run_id) {
      parts.push(el("p", { class: "lineage" }, "Re-check of an ", el("a", { href: `/runs/${run.parent_run_id}`, text: "earlier run" }),
        ", using the same reading of the invoice against today's vendors and purchase orders."));
    }
    if (audit && audit.length) {
      parts.push(el("div", { class: "audit" }, el("h3", { text: "Changes made from this invoice" }),
        el("ul", {}, audit.map((a) => el("li", {},
          el("span", { text: (AUDIT_TEXT[a.action] || (() => a.action))(a.detail || {}) }),
          el("span", { class: "muted", text: ` · by ${a.actor}, ${when(a.at)}` }))))));
    }
    if (parts.length) $("decision").append(...parts);
  }

  function renderOnboardEntry(run, me, canOnboard) {
    const box = $("onboard");
    box.replaceChildren();
    box.hidden = true;
    if (!canOnboard) return;
    const unknownVendor = (run.reasons || []).some((r) => r.rule === "VENDOR_UNKNOWN");
    const title = unknownVendor ? "New supplier? Add it from this invoice" : "No purchase order? Create one from this invoice";
    const text = unknownVendor
      ? "This supplier isn't in the vendor master, so the invoice was stopped. If you've verified the supplier, an admin can add it and a purchase order using the details the AI read, then re-check the invoice."
      : "No open purchase order covers this invoice. An admin can raise one using the details the AI read, then re-check the invoice.";
    const action = me.admin
      ? el("button", { class: "btn btn-primary", type: "button", onclick: () => openOnboardForm(run, me.csrf) }, unknownVendor ? "Review & add supplier" : "Review & create PO")
      : el("a", { class: "btn", href: `/admin?next=${encodeURIComponent(`/runs/${run.id}`)}` }, "Sign in as admin to fix this");
    box.append(el("div", { class: "onboard-entry" },
      el("div", {}, el("h3", { text: title }), el("p", { class: "muted", text })), action));
    box.hidden = false;
  }

  function moneyInput(name, value, label) {
    return el("input", { type: "text", inputmode: "decimal", name, value, autocomplete: "off", "aria-label": label, spellcheck: "false" });
  }

  async function openOnboardForm(run, csrf) {
    const box = $("onboard");
    box.replaceChildren(el("p", { class: "muted", text: "Preparing the form from the invoice…" }));
    let draft;
    try { draft = await api(`/api/admin/runs/${run.id}/onboarding`); }
    catch (e) { box.replaceChildren(el("div", { class: "alert alert-error", role: "alert", text: e.message })); return; }
    if (!draft.eligible) { box.replaceChildren(el("div", { class: "alert alert-info", text: draft.reason })); return; }

    const v = draft.vendor, po = draft.po;
    const linesBody = el("tbody");
    const totalCell = el("strong", { class: "num" });
    const status = el("p", { class: "form-status", role: "status" });
    const recalc = () => {
      let sum = 0;
      linesBody.querySelectorAll("tr").forEach((tr) => {
        const q = parseFloat(tr.querySelector('[name="quantity"]').value) || 0;
        const p = parseFloat(tr.querySelector('[name="unit_price"]').value) || 0;
        tr.querySelector(".line-total").textContent = inr(q * p);
        sum += q * p;
      });
      totalCell.textContent = inr(sum);
    };
    const addLine = (l = { description: "", quantity: "1", unit_price: "0" }) => {
      const tr = el("tr", {},
        el("td", {}, el("input", { type: "text", name: "description", value: l.description, "aria-label": "Line description", maxlength: "300", autocomplete: "off" })),
        el("td", { class: "r" }, moneyInput("quantity", l.quantity, "Quantity")),
        el("td", { class: "r" }, moneyInput("unit_price", l.unit_price, "Unit price, before tax")),
        el("td", { class: "r line-total num" }),
        el("td", {}, el("button", { class: "btn btn-ghost btn-icon btn-sm", type: "button", "aria-label": "Remove line",
          onclick: () => { if (linesBody.children.length > 1) { tr.remove(); recalc(); } } }, icon("x"))));
      tr.addEventListener("input", recalc);
      linesBody.append(tr);
    };
    po.lines.forEach(addLine);

    const field = (label, input, hint) => el("div", { class: "field" }, el("label", { for: input.id, text: label }), input, hint ? el("p", { class: "field-hint", text: hint }) : null);
    const inp = (id, value, extra = {}) => el("input", { id, name: id, type: "text", value: value ?? "", autocomplete: "off", ...extra });

    const vendorSection = v.exists
      ? el("fieldset", { class: "ob-section" }, el("legend", { text: "Supplier" }),
          el("p", {}, "Already in the vendor master: ", el("strong", { text: `${v.name} (${v.vendor_id})` }), ". Only a purchase order is needed."))
      : el("fieldset", { class: "ob-section" }, el("legend", { text: "New supplier" }),
          el("div", { class: "ob-grid" },
            field("Legal name", inp("vendor_name", v.name, { maxlength: "200", required: true })),
            field("GSTIN", inp("gstin", v.gstin, { maxlength: "20", spellcheck: "false" }), "15 characters, e.g. 27AAJCT4455L1Z3. Leave empty if the supplier has none.")));

    const poSection = el("fieldset", { class: "ob-section" }, el("legend", { text: "Purchase order" }),
      el("div", { class: "ob-grid" },
        field("PO number", inp("po_number", po.po_number, { maxlength: "32", spellcheck: "false", readonly: po.uses_invoice_reference || null }),
          po.uses_invoice_reference ? "Uses the PO number printed on the invoice." : "Next free number; you can change it."),
        field("Tax rate (%)", inp("tax_rate_percent", po.tax_rate_percent, { inputmode: "decimal" })),
        el("div", { class: "field ob-wide" }, el("label", { for: "po_description", text: "Description" }), inp("po_description", po.description, { maxlength: "300" }))),
      el("div", { class: "table-wrap" }, el("table", { class: "ob-lines" },
        el("thead", {}, el("tr", {}, el("th", { text: "Item" }), el("th", { class: "r", text: "Qty" }), el("th", { class: "r", text: "Unit price (net)" }), el("th", { class: "r", text: "Line total" }), el("th", { "aria-label": "Remove" }))),
        linesBody)),
      el("div", { class: "ob-total" },
        el("button", { class: "btn btn-ghost btn-sm", type: "button", onclick: () => { addLine(); recalc(); } }, "+ Add line"),
        el("span", {}, "PO total before tax: ", totalCell)),
      po.prices_were_tax_inclusive ? el("p", { class: "field-hint", text: "The invoice showed tax-inclusive prices; unit prices here are converted to before tax." }) : null);

    const submit = el("button", { class: "btn btn-primary", type: "submit" }, v.exists ? "Confirm & create PO" : "Confirm & add supplier");
    const form = el("form", { class: "ob-form", novalidate: true },
      el("div", { class: "ob-head" }, el("h3", { text: v.exists ? "Create a purchase order" : "Add supplier and purchase order" }),
        el("p", { class: "muted", text: "Pre-filled from what the AI read on the invoice. Check every field: future invoices from this supplier will be paid against what you confirm here." })),
      vendorSection, poSection,
      el("div", { class: "ob-actions" }, status,
        el("button", { class: "btn", type: "button", onclick: () => renderOnboardEntry(run, { admin: true, csrf }, true) }, "Cancel"), submit));
    recalc();

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const val = (n) => form.querySelector(`[name="${n}"]`)?.value.trim();
      const lines = [...linesBody.querySelectorAll("tr")].map((tr) => ({
        description: tr.querySelector('[name="description"]').value.trim(),
        quantity: tr.querySelector('[name="quantity"]').value.trim(),
        unit_price: tr.querySelector('[name="unit_price"]').value.trim(),
      }));
      if (lines.some((l) => !l.description || !(parseFloat(l.quantity) > 0) || !(parseFloat(l.unit_price) >= 0))) {
        status.textContent = "Every line needs an item, a quantity above 0 and a price."; status.className = "form-status error"; return;
      }
      const body = { vendor_name: v.exists ? v.name : val("vendor_name"), gstin: v.exists ? v.gstin : (val("gstin") || null),
        po_number: val("po_number"), po_description: val("po_description"), tax_rate_percent: val("tax_rate_percent"), lines };
      submit.disabled = true; status.className = "form-status"; status.textContent = "Saving…";
      try {
        const res = await api(`/api/admin/runs/${run.id}/onboard`, { method: "POST", json: body, headers: { "X-CSRF-Token": csrf } });
        showOnboarded(run, csrf, res);
      } catch (err) {
        submit.disabled = false; status.className = "form-status error"; status.textContent = err.message;
      }
    });
    box.replaceChildren(form);
    form.querySelector("input")?.focus();
  }

  function showOnboarded(run, csrf, res) {
    const recheck = el("button", { class: "btn btn-primary", type: "button" }, "Re-check invoice");
    recheck.addEventListener("click", async () => {
      recheck.disabled = true; recheck.textContent = "Starting…";
      try {
        const { run_id } = await api(`/api/admin/runs/${run.id}/recheck`, { method: "POST", headers: { "X-CSRF-Token": csrf } });
        navigateToRun(run_id);
      } catch (e) { recheck.disabled = false; recheck.textContent = "Re-check invoice"; toast(e.message, "error"); }
    });
    $("onboard").replaceChildren(el("div", { class: "onboard-entry done" },
      el("div", {}, el("h3", { text: "Saved" }), el("p", { class: "muted", text: res.message })), recheck));
    toast(res.message, "success");
    recheck.focus();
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
