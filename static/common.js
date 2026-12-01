// Shared helpers: API calls, formatting, toasts, mobile menu, footer contact links.
// All dynamic text is written with textContent / DOM nodes, never parsed as HTML (XSS-safe).
"use strict";

const IA = (() => {
  const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2 });
  const dateFmt = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const dayFmt = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k === "dataset") Object.assign(node.dataset, v);
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : String(v));
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    check: "M20 6 9 17l-5-5",
    x: "M18 6 6 18M6 6l12 12",
    alert: "M12 9v4m0 4h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z",
    dot: "M12 12h.01",
    skip: "M5 12h14",
    upload: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12",
    inbox: "M22 12h-6l-2 3h-4l-2-3H2M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z",
    menu: "M3 6h18M3 12h18M3 18h18",
    search: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zm10 2-4.3-4.3",
    refresh: "M21 12a9 9 0 1 1-2.6-6.4M21 3v6h-6",
    trash: "M3 6h18M8 6V4h8v2m-9 0 1 14h8l1-14",
    chevron: "m9 6 6 6-6 6",
  };
  function icon(name) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", ICONS[name] || ICONS.dot);
    svg.append(p);
    return svg;
  }

  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: { Accept: "application/json", ...(opts.headers || {}) }, credentials: "same-origin" };
    if (opts.json !== undefined) { init.body = JSON.stringify(opts.json); init.headers["Content-Type"] = "application/json"; }
    if (opts.form) init.body = opts.form;
    let res;
    try { res = await fetch(path, init); }
    catch { throw new Error("Can't reach the server. Check your connection and try again."); }
    let data = null;
    try { data = await res.json(); } catch { /* non-JSON */ }
    if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status}). Try again.`);
    return data;
  }

  function inr(v) {
    if (v === null || v === undefined || v === "") return "—";
    const n = Number(v);
    return Number.isFinite(n) ? inrFmt.format(n) : "—";
  }
  const when = (iso) => (iso ? dateFmt.format(new Date(iso)) : "—");
  const day = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso + (iso.length === 10 ? "T00:00:00" : ""));
    return Number.isNaN(d.getTime()) ? iso : dayFmt.format(d);
  };
  const ms = (v) => (v === null || v === undefined ? "—" : v < 1 ? "<1 ms" : v < 1000 ? `${v} ms` : `${(v / 1000).toFixed(1)} s`);
  const DECISION_LABEL = { APPROVE: "Approved", HOLD: "On hold", REJECT: "Rejected" };
  function decisionPill(decision, status) {
    if (status === "running") return el("span", { class: "pill pill-running" }, el("span", { class: "spinner", "aria-hidden": "true" }), "Running…");
    if (!decision) return el("span", { class: "pill pill-neutral", text: "—" });
    return el("span", { class: `pill pill-${decision}`, text: DECISION_LABEL[decision] || decision });
  }

  // ---- toasts (aria-live region)
  function toast(message, kind = "info", timeout = 5000) {
    let host = document.getElementById("toasts");
    if (!host) {
      host = el("div", { id: "toasts", class: "toasts", role: "status", "aria-live": "polite" });
      document.body.append(host);
    }
    const close = el("button", { type: "button", "aria-label": "Dismiss notification", text: "×" });
    const t = el("div", { class: `toast ${kind}` }, el("span", { text: message }), close);
    close.addEventListener("click", () => t.remove());
    host.append(t);
    if (timeout) setTimeout(() => t.remove(), timeout);
  }

  // ---- mobile menu
  // Sidebar navigation. Desktop: always visible. Below 1024px: a drawer opened by the menu button.
  function initNav() {
    const btn = document.querySelector(".menu-btn");
    const nav = document.getElementById("site-nav");
    const backdrop = document.getElementById("nav-backdrop");
    const setOpen = (open, returnFocus) => {
      document.body.classList.toggle("nav-open", open);
      nav.classList.toggle("open", open);
      btn.setAttribute("aria-expanded", String(open));
      btn.setAttribute("aria-label", open ? "Close menu" : "Open menu");
      if (open) nav.querySelector("a")?.focus();
      else if (returnFocus) btn.focus();
    };
    if (btn && nav) {
      btn.addEventListener("click", () => setOpen(!nav.classList.contains("open"), true));
      backdrop?.addEventListener("click", () => setOpen(false, true));
      nav.addEventListener("click", (e) => { if (e.target.closest("a")) setOpen(false, false); });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && nav.classList.contains("open")) setOpen(false, true);
      });
      window.matchMedia("(min-width: 1024px)").addEventListener("change", (m) => { if (m.matches) setOpen(false, false); });
    }
    const path = location.pathname.startsWith("/runs/") ? "/" : location.pathname;
    document.querySelectorAll("#site-nav a").forEach((a) => {
      if (a.getAttribute("href") === path) a.setAttribute("aria-current", "page");
    });
    // Status line at the foot of the sidebar: which AI reads invoices.
    const status = document.getElementById("nav-status");
    if (status) {
      config().then((c) => {
        const names = { claude: "Claude", gemini: "Gemini", mock: "Offline demo reader" };
        if (c.extractor) status.textContent = `AI reader: ${names[c.extractor] || c.extractor}`;
      });
    }
  }

  let configPromise = null;
  const config = () => (configPromise ||= api("/api/config").catch(() => ({ contact: {} })));

  async function initFooter() {
    const host = document.getElementById("footer-links");
    if (!host) return;
    const { contact = {} } = await config();
    const links = [];
    if (contact.email) links.push(el("a", { href: `mailto:${contact.email}`, text: contact.email }));
    if (contact.phone) links.push(el("a", { href: `tel:${contact.phone.replace(/[^+\d]/g, "")}`, text: contact.phone }));
    const safe = (u) => typeof u === "string" && u.startsWith("https://");
    if (safe(contact.linkedin)) links.push(el("a", { href: contact.linkedin, rel: "noopener noreferrer", target: "_blank", text: "LinkedIn" }));
    if (safe(contact.github)) links.push(el("a", { href: contact.github, rel: "noopener noreferrer", target: "_blank", text: "GitHub" }));
    host.replaceChildren(...links);
    const by = document.getElementById("footer-by");
    if (by && contact.name) by.textContent = `Built by ${contact.name}`;
  }

  document.addEventListener("DOMContentLoaded", () => { initNav(); initFooter(); });
  return { el, icon, api, inr, when, day, ms, decisionPill, toast, config, DECISION_LABEL };
})();
