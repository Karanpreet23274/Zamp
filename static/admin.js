// Admin page: sign in (argon2-verified on the server), reset demo data, sign out. CSRF token sent on every change.
"use strict";

(() => {
  const { api, toast } = IA;
  const $ = (id) => document.getElementById(id);
  let csrf = null;

  document.addEventListener("DOMContentLoaded", async () => {
    $("login-form").addEventListener("submit", login);
    $("logout-btn").addEventListener("click", logout);
    $("reset-btn").addEventListener("click", confirmReset);
    try {
      const me = await api("/api/auth/me");
      show(me.admin, me.csrf);
      const next = new URLSearchParams(location.search).get("next");
      if (me.admin && next && /^\/runs\/[0-9a-f-]{36}$/.test(next)) location.replace(next);
    } catch {
      show(false);
    }
  });

  function show(isAdmin, token) {
    csrf = token || null;
    $("login-card").hidden = isAdmin;
    $("admin-card").hidden = !isAdmin;
  }

  function setLoginError(msg) {
    $("login-error").textContent = msg || "";
    $("login-error").hidden = !msg;
    $("password").setAttribute("aria-invalid", msg ? "true" : "false");
  }

  async function login(e) {
    e.preventDefault();
    const password = $("password").value;
    if (!password) { setLoginError("Enter the admin password."); $("password").focus(); return; }
    setLoginError("");
    const btn = $("login-btn");
    btn.disabled = true;
    btn.textContent = "Signing in…";
    try {
      const res = await api("/api/auth/login", { method: "POST", json: { password } });
      $("password").value = "";
      show(true, res.csrf);
      // Came from a run's "sign in to fix this" link: go straight back to it (only same-site run pages).
      const next = new URLSearchParams(location.search).get("next");
      if (next && /^\/runs\/[0-9a-f-]{36}$/.test(next)) { location.href = next; return; }
      toast("Signed in as admin.", "success");
    } catch (err) {
      setLoginError(err.message);
      $("password").focus();
    } finally {
      btn.disabled = false;
      btn.textContent = "Sign in";
    }
  }

  async function logout() {
    try { await api("/api/auth/logout", { method: "POST" }); } catch { /* cookie cleared anyway on next load */ }
    show(false);
    toast("Signed out.", "success");
  }

  function confirmReset() {
    const clear = $("clear-runs").checked;
    $("confirm-text").textContent = clear
      ? "PO balances return to full, the ledger is emptied and all run history is deleted. This can't be undone."
      : "PO balances return to full and the ledger is emptied. Run history is kept.";
    const dlg = $("confirm-dialog");
    dlg.returnValue = "";
    dlg.showModal();
    dlg.addEventListener("close", async () => {
      if (dlg.returnValue !== "confirm") return;
      const btn = $("reset-btn");
      btn.disabled = true;
      try {
        const res = await api("/api/admin/reset", { method: "POST", json: { clear_runs: clear }, headers: { "X-CSRF-Token": csrf || "" } });
        toast(res.message, "success");
      } catch (err) {
        toast(err.message, "error");
        if (/sign in/i.test(err.message)) show(false);
      } finally {
        btn.disabled = false;
      }
    }, { once: true });
  }
})();
