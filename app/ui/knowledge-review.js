(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { csrf: "", items: [], index: -1, source: null, unit: null, approved: new Set(), loading: false, busy: false, conflict: false, missing: false };

  function message(text, kind = "") {
    $("review-status").textContent = text;
    $("review-status").className = `notice${kind ? ` notice--${kind}` : ""}`;
  }
  async function api(path, options = {}) {
    const headers = { Accept: "application/json" };
    if (options.body) headers["Content-Type"] = "application/json";
    if (options.method && options.method !== "GET") headers["X-CSRF-Token"] = state.csrf;
    const response = await fetch(`/api/v1/admin/${path}`, { ...options, headers, credentials: "same-origin", cache: "no-store" });
    if (response.status === 401) { window.location.replace("/admin/login"); throw new Error("Your session expired. Sign in again."); }
    const payload = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = typeof payload?.error?.message === "string" ? payload.error.message
        : typeof payload?.detail?.error?.message === "string" ? payload.detail.error.message
          : typeof payload?.detail === "string" ? payload.detail : `The request failed (${response.status}). Try again.`;
      const error = new Error(detail);
      error.status = response.status;
      throw error;
    }
    return payload;
  }
  const json = (method, body) => ({ method, body: JSON.stringify(body) });
  const currentItem = () => state.items[state.index] || null;
  const noteKey = (item) => `${item.source_id}/${item.unit_id}`;

  function syncControls() {
    const disabled = !state.csrf || state.loading || state.busy;
    $("logout").disabled = disabled;
    $("refresh-queue").disabled = disabled;
    $("refresh-queue-empty").disabled = disabled;
    $("previous-note").disabled = disabled || state.index <= 0;
    $("next-note").disabled = disabled || state.index < 0 || state.index >= state.items.length;
    for (const button of document.querySelectorAll(".topic-action")) button.disabled = disabled || !state.unit || state.missing || state.conflict;
    $("reload-current").disabled = disabled;
    $("retry-load").disabled = disabled;
    $("retry-note").disabled = disabled;
    $("remove-note").disabled = disabled || !state.unit || state.missing || state.conflict;
    $("remove-source-notes").disabled = disabled || !state.unit || state.missing || state.conflict;
  }
  function renderProgress() {
    const total = state.items.length;
    const completed = state.approved.size;
    if (state.index >= total && total > 0) {
      $("review-position").textContent = "End of this list";
      $("review-progress").textContent = `${completed} approved this session · ${total} notes in this worklist`;
    } else if (state.index < 0 || total === 0) {
      $("review-position").textContent = "No pending notes";
      $("review-progress").textContent = `${completed} approved this session`;
    } else {
      $("review-position").textContent = `Note ${state.index + 1} of ${total}`;
      $("review-progress").textContent = `${completed} approved this session · ${total} pending when you started`;
    }
  }
  function renderItem() {
    const item = currentItem();
    const atEnd = state.index >= state.items.length && state.items.length > 0;
    const empty = state.items.length === 0;
    $("review-card").hidden = !item;
    $("queue-empty").hidden = Boolean(item);
    $("queue-empty-title").textContent = empty ? "No pending notes." : "You reached the end of this worklist.";
    $("queue-empty-copy").textContent = empty
      ? "There are no pending notes in the managed knowledge library. Refresh to check again."
      : "Next may have skipped pending notes. Go back to revisit this session, or refresh for the current pending queue.";
    $("missing-note").hidden = !state.missing;
    $("note-content-panel").hidden = !state.unit;
    $("suggestion-panel").hidden = !state.unit?.result;
    $("conflict-panel").hidden = !state.conflict;
    $("retry-note").hidden = !state.noteLoadError;
    $("topic-actions").hidden = !state.unit;
    if (item) {
      $("review-source").textContent = item.source_path || item.source_title || "Knowledge source";
      $("review-key").textContent = item.key || item.unit_id;
      $("review-meta").textContent = [item.kind || "text", state.unit ? `Current status: ${(state.unit.label || state.unit.result || {}).status || "pending"}` : "Loading note"].join(" · ");
    }
    if (state.unit) {
      $("review-content").textContent = state.unit.label?.content ?? state.unit.content ?? "";
      $("suggestion-content").textContent = state.unit.result?.content || "";
      $("suggestion-meta").textContent = [`Suggested topics: ${(state.unit.result?.topics || []).join(", ") || "none"}`, `Status: ${state.unit.result?.status || "pending"}`, state.unit.result?.reason].filter(Boolean).join(" · ");
    }
    renderProgress();
    syncControls();
    if (atEnd) $("previous-note").focus({ preventScroll: true });
  }
  async function loadQueue() {
    if (state.busy || state.loading) return;
    state.loading = true;
    state.noteLoadError = false;
    syncControls();
    message("Loading pending notes across all sources…");
    try {
      const response = await api("knowledge/review-queue");
      state.items = (Array.isArray(response?.data) ? response.data : []).filter((item) => (item.status || "pending") === "pending");
      state.approved.clear();
      state.index = state.items.length ? 0 : -1;
      $("review-session").hidden = false;
      await loadCurrent();
      if (!state.items.length) message("No pending notes in the managed knowledge library.", "success");
    } catch (error) {
      message(error.message, "error");
      $("retry-load").hidden = false;
    } finally {
      state.loading = false;
      syncControls();
    }
  }
  async function loadCurrent() {
    state.source = null;
    state.unit = null;
    state.missing = false;
    state.conflict = false;
    state.noteLoadError = false;
    const item = currentItem();
    if (!item) {
      renderItem();
      return;
    }
    try {
      const source = await api(`knowledge/sources/${encodeURIComponent(item.source_id)}`);
      state.source = source;
      state.unit = (source.units || []).find((unit) => String(unit.id) === String(item.unit_id)) || null;
      state.missing = !state.unit;
      renderItem();
      message(state.missing ? "This note disappeared from its source. No other note was substituted." : "Choose a topic to approve this note and open the next one.", state.missing ? "warning" : "");
    } catch (error) {
      state.noteLoadError = true;
      renderItem();
      message(`Could not load this note: ${error.message}`, "error");
    }
  }
  async function navigate(index) {
    if (state.busy || state.loading || index < 0 || index > state.items.length) return;
    state.loading = true;
    state.index = index;
    state.noteLoadError = false;
    syncControls();
    if (index >= state.items.length) {
      renderItem();
      message("You reached the end of this worklist. You can go back or refresh for pending notes.", "success");
      state.loading = false;
      syncControls();
      return;
    }
    message("Loading note…");
    await loadCurrent();
    state.loading = false;
    syncControls();
  }
  async function approve(topics) {
    const item = currentItem();
    if (!item || !state.unit || state.busy || state.loading) return;
    state.busy = true;
    state.conflict = false;
    syncControls();
    message("Saving approval…");
    try {
      const content = state.unit.label?.content ?? state.unit.content ?? "";
      await api(`knowledge/sources/${encodeURIComponent(item.source_id)}/labels/${encodeURIComponent(item.unit_id)}`, json("PUT", {
        revision: state.source.revision,
        content,
        topics,
        status: "approved",
        note: state.unit.label?.note || "",
      }));
      state.approved.add(noteKey(item));
      item.status = "approved";
      item.topics = topics;
      const next = state.index + 1;
      message("Approved. Opening the next note…", "success");
      state.busy = false;
      await navigate(next);
    } catch (error) {
      state.conflict = true;
      $("conflict-message").textContent = error.status === 409
        ? "This source changed while you were reviewing it. Reload the note, then approve again."
        : "The approval could not be confirmed. Reload the note before trying again.";
      renderItem();
      message($("conflict-message").textContent, "warning");
    } finally {
      state.busy = false;
      syncControls();
    }
  }
  async function reloadCurrent() {
    if (state.busy || state.loading || !currentItem()) return;
    state.loading = true;
    syncControls();
    message("Reloading the latest source note…");
    await loadCurrent();
    state.loading = false;
    syncControls();
  }
  async function removeCurrentNote({ skipConfirmation = false } = {}) {
    const item = currentItem();
    if (!item || !state.unit || state.busy || state.loading || state.missing || state.conflict) return;
    if (!skipConfirmation && !window.confirm("Remove this note from the knowledge library? It will be marked rejected and kept in Reviewed so you can restore it later.")) return;
    state.busy = true;
    syncControls();
    message("Removing this note from the library…");
    try {
      const content = state.unit.label?.content ?? state.unit.content ?? "";
      await api(`knowledge/sources/${encodeURIComponent(item.source_id)}/labels/${encodeURIComponent(item.unit_id)}`, json("PUT", {
        revision: state.source.revision,
        content,
        topics: [],
        status: "rejected",
        note: "Removed from standalone review.",
      }));
      item.status = "rejected";
      item.topics = [];
      state.busy = false;
      await navigate(state.index + 1);
    } catch (error) {
      state.conflict = error.status === 409;
      if (state.conflict) $("conflict-message").textContent = "This source changed while you were reviewing it. Reload the note before removing it.";
      renderItem();
      message(state.conflict ? $("conflict-message").textContent : error.message, state.conflict ? "warning" : "error");
    } finally {
      state.busy = false;
      syncControls();
    }
  }
  async function removeSourceNotes() {
    const item = currentItem();
    if (!item || !state.unit || state.busy || state.loading || state.missing || state.conflict) return;
    const count = state.source?.units?.length || 0;
    if (!count || !window.confirm(`Remove all ${count} notes in “${item.source_title || "this source"}” from the knowledge library? This includes approved notes. They will be marked rejected and kept in Reviewed so you can restore them later.`)) return;
    state.busy = true;
    syncControls();
    message("Removing this source’s notes from the library…");
    try {
      await api(`knowledge/sources/${encodeURIComponent(item.source_id)}/remove-notes`, json("POST", { revision: state.source.revision }));
      for (const entry of state.items) {
        if (String(entry.source_id) === String(item.source_id)) {
          entry.status = "rejected";
          entry.topics = [];
        }
      }
      const next = state.items.findIndex((entry, index) => index > state.index && (entry.status || "pending") === "pending");
      state.busy = false;
      await navigate(next < 0 ? state.items.length : next);
    } catch (error) {
      state.conflict = error.status === 409;
      if (state.conflict) $("conflict-message").textContent = "This source changed while you were reviewing it. Reload the note before removing its notes.";
      renderItem();
      message(state.conflict ? $("conflict-message").textContent : error.message, state.conflict ? "warning" : "error");
    } finally {
      state.busy = false;
      syncControls();
    }
  }
  async function initialize() {
    state.loading = true;
    syncControls();
    try {
      const session = await api("session");
      if (!session?.authenticated || !session.csrf_token) { window.location.replace("/admin/login"); return; }
      state.csrf = session.csrf_token;
      $("review-session").hidden = false;
      $("retry-load").hidden = true;
      state.loading = false;
      await loadQueue();
    } catch (error) {
      message(error.message, "error");
      $("retry-load").hidden = false;
    } finally {
      state.loading = false;
      syncControls();
    }
  }
  $("previous-note").addEventListener("click", () => navigate(state.index - 1));
  $("next-note").addEventListener("click", () => navigate(state.index + 1));
  $("refresh-queue").addEventListener("click", loadQueue);
  $("refresh-queue-empty").addEventListener("click", loadQueue);
  $("reload-current").addEventListener("click", reloadCurrent);
  $("remove-note").addEventListener("click", removeCurrentNote);
  $("remove-source-notes").addEventListener("click", removeSourceNotes);
  document.addEventListener("keydown", (event) => {
    if (event.repeat || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.target instanceof HTMLElement && (event.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName))) return;
    const key = event.key.toLowerCase();
    if (key === "r") {
      if ($("remove-note").disabled) return;
      event.preventDefault();
      removeCurrentNote({ skipConfirmation: true });
      return;
    }
    const topics = { b: ["brewing"], t: ["tweaking"], a: ["brewing", "tweaking"] }[key];
    if (!topics || state.busy || state.loading || !state.unit || state.missing || state.conflict || !state.csrf) return;
    const button = [...document.querySelectorAll(".topic-action")].find((candidate) => candidate.dataset.topics === topics.join(","));
    if (!button || button.disabled) return;
    event.preventDefault();
    approve(topics);
  });
  $("retry-note").addEventListener("click", () => navigate(state.index));
  $("retry-load").addEventListener("click", initialize);
  for (const button of document.querySelectorAll(".topic-action")) button.addEventListener("click", () => {
    const topics = button.dataset.topics.split(",");
    approve(topics);
  });
  $("logout").addEventListener("click", async () => {
    try { await api("logout", { method: "POST" }); }
    finally { window.location.replace("/admin/login"); }
  });
  initialize();
})();
