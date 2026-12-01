// POs & Vendors page.
"use strict";

(() => {
  const { el, icon, api, inr } = IA;
  const $ = (id) => document.getElementById(id);

  document.addEventListener("DOMContentLoaded", async () => {
    IA.config().then((c) => { if (c.tolerance) $("tolerance").textContent = c.tolerance; });
    let data;
    try {
      data = await api("/api/master");
    } catch (e) {
      const err = el("div", { class: "card-body" }, el("div", { class: "alert alert-error", role: "alert", text: `Couldn't load procurement data. ${e.message}` }));
      $("po-body").replaceChildren(err);
      $("v-body").replaceChildren();
      return;
    }
    renderPOs(data.purchase_orders);
    renderVendors(data.vendors);
  });

  function renderPOs(pos) {
    if (!pos.length) {
      $("po-body").replaceChildren(el("div", { class: "empty" }, icon("inbox"), el("h3", { text: "No purchase orders" }),
        el("p", { text: "Load PO data to start matching invoices." })));
      return;
    }
    const rows = pos.map((p) => {
      const net = Number(p.net_amount), billed = Number(p.billed_amount);
      const pct = net > 0 ? Math.min(100, Math.round((billed / net) * 100)) : 0;
      const bar = el("div", { class: `progress${pct >= 100 ? " full" : ""}`, role: "progressbar", "aria-valuenow": pct, "aria-valuemin": 0, "aria-valuemax": 100, "aria-label": `${pct}% billed` }, el("span"));
      bar.firstChild.style.width = `${pct}%`;
      return el("tr", {},
        el("td", { "data-label": "PO", class: "mono" }, p.po_number, p.created_from_run ? el("div", {}, el("a", { class: "tag tag-new", href: `/runs/${p.created_from_run}`, text: "Added from invoice" })) : null),
        el("td", { "data-label": "Vendor" }, p.vendor_name || p.vendor_id, el("div", { class: "cell-sub", text: p.description })),
        el("td", { "data-label": "Lines" }, el("ul", { class: "small", "aria-label": "PO lines" },
          p.lines.map((l) => el("li", { text: `${Number(l.quantity)} × ${l.description} @ ${inr(l.unit_price)}` })))),
        el("td", { "data-label": "Net value", class: "r num", text: inr(p.net_amount) }),
        el("td", { "data-label": "Billed", class: "r num", text: inr(p.billed_amount) }),
        el("td", { "data-label": "Remaining", class: "r num", text: inr(p.remaining) }),
        el("td", { "data-label": "Used" }, bar, el("div", { class: "cell-sub num", text: `${pct}% billed` })),
      );
    });
    $("po-body").replaceChildren(el("div", { class: "table-wrap" }, el("table", { class: "runs-table" },
      el("thead", {}, el("tr", {}, ["PO", "Vendor", "Lines", "Net value", "Billed", "Remaining", "Used"].map((h, i) =>
        el("th", { scope: "col", class: [3, 4, 5].includes(i) ? "r" : null, text: h })))),
      el("tbody", {}, rows))));
  }

  function renderVendors(vendors) {
    if (!vendors.length) {
      $("v-body").replaceChildren(el("div", { class: "empty" }, icon("inbox"), el("h3", { text: "No vendors" }), el("p", { text: "The vendor master is empty." })));
      return;
    }
    const rows = vendors.map((v) => el("tr", {},
      el("td", { "data-label": "ID", class: "mono", text: v.vendor_id }),
      el("td", { "data-label": "Name" }, v.name, v.onboarded_from_run ? el("div", {}, el("a", { class: "tag tag-new", href: `/runs/${v.onboarded_from_run}`, text: "Added from invoice" })) : null),
      el("td", { "data-label": "GSTIN", class: "mono", text: v.gstin || "—" }),
      el("td", { "data-label": "Status" }, el("span", { class: `pill ${v.status === "approved" ? "pill-APPROVE" : "pill-REJECT"}`, text: v.status === "approved" ? "Approved" : "Blocked" })),
    ));
    $("v-body").replaceChildren(el("div", { class: "table-wrap" }, el("table", { class: "runs-table" },
      el("thead", {}, el("tr", {}, ["ID", "Name", "GSTIN", "Status"].map((h) => el("th", { scope: "col", text: h })))),
      el("tbody", {}, rows))));
  }
})();
