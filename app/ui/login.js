(() => {
  "use strict";
  const form = document.querySelector("#login-form");
  const fields = document.querySelector("#login-fields");
  const password = document.querySelector("#password");
  const status = document.querySelector("#login-status");
  const setup = document.querySelector("#setup-panel");
  const retry = document.querySelector("#retry-session");
  const submit = document.querySelector("#login-submit");
  let busy = false;

  async function request(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      return await fetch(`/api/v1/admin/${path}`, { ...options, credentials: "same-origin", cache: "no-store", signal: controller.signal, headers: { Accept: "application/json", ...options.headers } });
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The server took too long to respond. Check your connection and try again.");
      throw error;
    } finally { clearTimeout(timeout); }
  }

  function message(text, kind = "") {
    status.textContent = text;
    status.className = `notice${kind ? ` notice--${kind}` : ""}`;
    status.hidden = !text;
  }

  async function checkSession() {
    if (busy) return;
    busy = true;
    fields.disabled = true;
    retry.hidden = true;
    message("Checking server setup…");
    try {
      const response = await request("session");
      if (!response.ok) throw new Error("Could not check admin access. Check your connection and try again.");
      const session = await response.json();
      if (session.authenticated) {
        window.location.replace("/admin");
        return;
      }
      if (typeof session.configured !== "boolean") throw new Error("The server returned an unreadable setup status. Try again.");
      form.hidden = !session.configured;
      setup.hidden = session.configured;
      fields.disabled = !session.configured;
      retry.hidden = session.configured;
      message(session.configured ? "" : "Admin access has not been configured on this server.", session.configured ? "" : "warning");
      if (session.configured) password.focus();
    } catch (error) {
      message(error instanceof Error ? error.message : "Could not check admin access. Try again.", "error");
      retry.hidden = false;
    } finally {
      busy = false;
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || !form.reportValidity()) return;
    busy = true;
    const body = JSON.stringify({ password: password.value });
    fields.disabled = true;
    submit.textContent = "Signing in…";
    message("Checking your credentials…");
    try {
      const response = await request("login", {
        method: "POST", headers: { "Content-Type": "application/json" }, body,
      });
      let payload;
      try { payload = await response.json(); } catch (_) { payload = null; }
      if (!response.ok) {
        if (response.status === 429) throw new Error("Too many sign-in attempts. Wait a few minutes before trying again.");
        if (response.status === 401) throw new Error("The admin password was not accepted. Check it and try again.");
        const detail = payload && payload.error && typeof payload.error.message === "string" ? payload.error.message : payload && typeof payload.detail === "string" ? payload.detail : "Sign-in failed. Check your connection and try again.";
        throw new Error(detail);
      }
      if (!payload || !payload.authenticated) throw new Error("Sign-in could not be confirmed. Try again.");
      password.value = "";
      window.location.replace("/admin");
    } catch (error) {
      fields.disabled = false;
      message(error instanceof Error ? error.message : "Sign-in failed. Try again.", "error");
      password.focus();
    } finally {
      busy = false;
      submit.textContent = "Sign in ↗";
    }
  });
  retry.addEventListener("click", checkSession);
  window.addEventListener("pageshow", (event) => { if (event.persisted) checkSession(); });
  checkSession();
})();
