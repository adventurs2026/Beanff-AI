(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { csrf: "", source: null, unitId: null, unitFilter: "pending", sources: [], reviewQueue: [], reviewQueueFilter: "pending", reviewQueueSearch: "", reviewQueueLoading: false, reviewQueueDataSignature: "", reviewQueueRenderSignature: "", busy: false, loading: false, conflict: false, sourceDirty: false, reviewDirty: false, configLoaded: false, configDirty: false, models: null, modelsLoading: false, listLoading: false, timer: null, listSignature: "", rebuild: null };

  function message(text, kind = "") {
    $("page-message").textContent = text;
    $("page-message").className = `notice${kind ? ` notice--${kind}` : ""}`;
    $("page-message").hidden = !text;
  }
  function redirect() {
    state.csrf = "";
    clearTimeout(state.timer);
    syncControls();
    window.location.replace("/admin/login");
  }
  async function api(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 60000);
    const multipart = options.body instanceof FormData;
    try {
      const response = await fetch(`/api/v1/admin/${path}`, {
        ...options, credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: { Accept: "application/json", ...(options.body && !multipart ? { "Content-Type": "application/json" } : {}), ...(options.method && options.method !== "GET" ? { "X-CSRF-Token": state.csrf } : {}) },
      });
      if (response.status === 401) { redirect(); throw new Error("Your session expired. Sign in again."); }
      const payload = await response.json().catch(() => null);
      if (!response.ok) {
        const detail = typeof payload?.error?.message === "string" ? payload.error.message : typeof payload?.detail?.error?.message === "string" ? payload.detail.error.message : typeof payload?.detail === "string" ? payload.detail : typeof payload?.error === "string" ? payload.error : `The request failed (${response.status}). Try again.`;
        const error = new Error(detail);
        error.status = response.status;
        throw error;
      }
      return payload;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The server took too long to respond. Your edits are still here. Check the library before repeating an upload or rebuild.");
      throw error;
    } finally { clearTimeout(timeout); }
  }
  const json = (method, body) => ({ method, body: JSON.stringify(body) });
  const sourcePath = () => `knowledge/sources/${encodeURIComponent(state.source.id)}`;
  const units = () => state.source?.units || [];
  const currentUnit = () => units().find((unit) => String(unit.id) === String(state.unitId));
  const reviewStatus = (unit) => (unit.label || unit.result || {}).status || "pending";
  const visibleUnits = () => units().filter((unit) => state.unitFilter === "pending" ? reviewStatus(unit) === "pending" : reviewStatus(unit) !== "pending");
  const unsaved = () => state.sourceDirty || state.reviewDirty;
  const discardAllowed = () => !unsaved() || window.confirm("Discard the unsaved source details and note review?");

  function syncControls() {
    const disabled = !state.csrf || state.busy || state.loading;
    document.querySelectorAll("fieldset[data-auth]").forEach((field) => { field.disabled = disabled; });
    $("config-fields").disabled = disabled || !state.configLoaded;
    document.querySelectorAll("button").forEach((button) => { button.disabled = disabled; });
    $("retry-load").disabled = state.busy || state.loading;
    $("refresh-processing-models").disabled = disabled || state.modelsLoading || !state.configLoaded;
    $("unit-select").disabled = disabled;
    const visible = visibleUnits();
    const index = visible.findIndex((unit) => String(unit.id) === String(state.unitId));
    $("previous-unit").disabled = disabled || index <= 0;
    $("next-unit").disabled = disabled || index < 0 || index >= visible.length - 1;
    if (state.conflict) {
      ["source-form", "replace-form", "review-form"].forEach((id) => { $(id).querySelector("fieldset").disabled = true; });
      ["retry-source", "reprocess-source", "toggle-source"].forEach((id) => { $(id).disabled = true; });
    }
    $("source-dirty").hidden = !state.sourceDirty;
    $("review-dirty").textContent = state.reviewDirty ? "Unsaved review changes" : "Only approved notes are used in answers.";
    $("conflict").hidden = !state.conflict;
    const rebuilding = ["queued", "running", "pending", "indexing", "processing"].includes(state.rebuild?.status);
    $("rebuild-reuse").disabled = disabled || rebuilding;
    $("rebuild-reprocess").disabled = disabled || rebuilding;
  }
  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function jobText(job) {
    if (!job) return "Waiting for processing";
    const pieces = [job.status || "pending", job.stage].filter(Boolean);
    if (Number(job.total) > 0) pieces.push(`${Number(job.completed) || 0} / ${job.total}`);
    return pieces.join(" · ");
  }
  function renderList() {
    const signature = JSON.stringify([state.sources, state.source?.id]);
    if (signature === state.listSignature) return;
    state.listSignature = signature;
    const list = $("source-list");
    const focusedId = list.contains(document.activeElement) ? document.activeElement.dataset.sourceId : null;
    list.replaceChildren();
    $("source-count").textContent = String(state.sources.length);
    if (!state.sources.length) list.append(element("p", "empty-copy", "Your shelf is empty. Upload a document or add a YouTube video to begin."));
    for (const source of state.sources) {
      const button = element("button", `source-card${source.enabled === false ? " is-inactive" : ""}`);
      button.type = "button";
      button.dataset.sourceId = String(source.id);
      button.setAttribute("aria-pressed", String(String(state.source?.id) === String(source.id)));
      button.append(element("span", "source-kind", source.kind || "document"));
      if (source.enabled === false) button.append(element("span", "inactive-label", "Inactive"));
      button.append(element("strong", "", source.title || source.filename || "Untitled source"));
      button.append(element("span", "source-detail", `${source.unit_count || 0} notes · ${source.pending_count || 0} awaiting review`));
      if (Number(source.job?.total) > 0) {
        const progress = element("progress");
        progress.max = Number(source.job.total);
        progress.value = Math.max(0, Number(source.job.completed) || 0);
        progress.setAttribute("aria-label", `Processing ${source.title || "source"}`);
        button.append(progress);
      }
      button.append(element("span", "source-detail", jobText(source.job)));
      if (source.job?.error) button.append(element("span", "source-error", String(source.job.error)));
      if (source.job?.next_retry_at && source.job.status !== "complete") button.append(element("span", "source-detail", `Next retry: ${new Date(source.job.next_retry_at * 1000).toLocaleString()}`));
      button.addEventListener("click", () => selectSource(source.id));
      list.append(button);
      if (focusedId === String(source.id)) button.focus({ preventScroll: true });
    }
    syncControls();
  }
  function renderReviewQueue() {
    const signature = JSON.stringify([state.reviewQueueFilter, state.reviewQueueSearch, state.source?.id, state.unitId, state.reviewQueueDataSignature]);
    if (signature === state.reviewQueueRenderSignature) return;
    state.reviewQueueRenderSignature = signature;
    const list = $("all-notes-list");
    const focusedKey = list.contains(document.activeElement) ? document.activeElement.dataset.queueKey : null;
    const pending = state.reviewQueue.filter((item) => (item.status || "pending") === "pending");
    const reviewed = state.reviewQueue.filter((item) => (item.status || "pending") !== "pending");
    const search = state.reviewQueueSearch.trim().toLocaleLowerCase();
    const visible = (state.reviewQueueFilter === "pending" ? pending : reviewed).filter((item) => !search || [item.source_title, item.source_path, item.key, item.preview, ...(item.topics || [])].join(" ").toLocaleLowerCase().includes(search));
    $("all-pending-count").textContent = String(pending.length);
    $("all-reviewed-count").textContent = String(reviewed.length);
    $("all-pending-tab").setAttribute("aria-pressed", String(state.reviewQueueFilter === "pending"));
    $("all-reviewed-tab").setAttribute("aria-pressed", String(state.reviewQueueFilter === "reviewed"));
    list.replaceChildren();
    if (!visible.length) {
      list.append(element("p", "empty-copy", search ? "No notes match your search." : state.reviewQueueFilter === "pending" ? "No notes are waiting for review." : "No reviewed notes yet."));
      return;
    }
    for (const item of visible) {
      const button = element("button", "all-note");
      button.type = "button";
      button.dataset.sourceId = String(item.source_id);
      button.dataset.unitId = String(item.unit_id);
      button.dataset.queueKey = `${item.source_id}/${item.unit_id}`;
      button.setAttribute("aria-pressed", String(String(state.source?.id) === String(item.source_id) && String(state.unitId) === String(item.unit_id)));
      button.append(element("span", "all-note-source", item.source_path || item.source_title || "Untitled source"));
      button.append(element("strong", "", `${item.key || item.unit_id} · ${item.status || "pending"}`));
      button.append(element("span", "all-note-preview", item.preview || "No text preview available."));
      button.addEventListener("click", () => selectSource(item.source_id, false, false, item.unit_id));
      list.append(button);
      if (focusedKey === button.dataset.queueKey) button.focus({ preventScroll: true });
    }
  }
  async function loadReviewQueue() {
    if (state.reviewQueueLoading || !state.csrf) return;
    state.reviewQueueLoading = true;
    try {
      const data = await api("knowledge/review-queue");
      const items = Array.isArray(data?.data) ? data.data : [];
      state.reviewQueueDataSignature = JSON.stringify(items);
      state.reviewQueue = items;
      renderReviewQueue();
      const pending = state.reviewQueue.filter((item) => (item.status || "pending") === "pending").length;
      const reviewed = state.reviewQueue.length - pending;
      $("review-queue-status").textContent = `${pending} pending · ${reviewed} reviewed across the full library.`;
    } catch (error) {
      $("review-queue-status").textContent = `Could not refresh all notes: ${error.message}`;
    } finally { state.reviewQueueLoading = false; }
  }
  function updateRevisionNotice() {
    const item = state.sources.find((source) => String(source.id) === String(state.source?.id));
    const changed = Boolean(item && String(item.revision) !== String(state.source.revision));
    $("source-update").hidden = !changed;
    $("source-update").textContent = "New source content or review changes are available. Reload this source when you are ready; your open editor is not refreshed automatically.";
  }
  async function loadList() {
    if (state.listLoading || !state.csrf) return;
    state.listLoading = true;
    try {
      const data = await api("knowledge/sources");
      state.sources = Array.isArray(data?.data) ? data.data : [];
      state.rebuild = data?.rebuild || {};
      renderList();
      updateRevisionNotice();
      $("list-message").textContent = "";
      const worker = data?.worker || {};
      $("worker-status").textContent = worker.error ? `Worker needs attention: ${worker.error}` : worker.heartbeat ? `Last heartbeat: ${new Date(worker.heartbeat * 1000).toLocaleString()}` : "No heartbeat yet. Processing needs the background worker running.";
      $("rebuild-status").textContent = state.rebuild.error ? `Rebuild ${state.rebuild.status || "failed"}: ${state.rebuild.error}` : `Rebuild: ${state.rebuild.status || "idle"}`;
      $("rebuild-status").className = `notice${state.rebuild.error ? " notice--error" : ""}`;
      await loadReviewQueue();
      syncControls();
    } catch (error) {
      $("list-message").textContent = `Could not refresh the library: ${error.message} Retrying automatically.`;
      $("retry-load").hidden = false;
    } finally { state.listLoading = false; }
  }
  function schedulePoll() {
    clearTimeout(state.timer);
    if (!state.csrf) return;
    state.timer = setTimeout(async () => { if (!document.hidden) await Promise.allSettled([loadList(), loadVpn()]); schedulePoll(); }, 5000);
  }
  function captureReview() {
    return { content: $("review-content").value, topics: ["brewing", "tweaking"].filter((topic) => $(`topic-${topic}`).checked), status: $("review-status").value, note: $("review-note").value };
  }
  function fillReview(review) {
    $("review-content").value = review.content ?? "";
    $("review-status").value = ["pending", "approved", "rejected"].includes(review.status) ? review.status : "pending";
    $("review-note").value = review.note || "";
    for (const topic of ["brewing", "tweaking"]) $(`topic-${topic}`).checked = (review.topics || []).includes(topic);
  }
  function renderUnitOptions() {
    const pendingCount = units().filter((unit) => reviewStatus(unit) === "pending").length;
    const reviewedCount = units().length - pendingCount;
    $("pending-count").textContent = String(pendingCount);
    $("reviewed-count").textContent = String(reviewedCount);
    $("pending-tab").setAttribute("aria-pressed", String(state.unitFilter === "pending"));
    $("reviewed-tab").setAttribute("aria-pressed", String(state.unitFilter === "reviewed"));
    $("active-queue-name").textContent = state.unitFilter === "pending" ? "pending review" : "reviewed";
    $("unit-select").replaceChildren();
    visibleUnits().forEach((unit, index) => {
      const status = reviewStatus(unit);
      const option = element("option", "", `${index + 1} / ${visibleUnits().length} · ${status} · ${String(unit.key || unit.id).slice(0, 65)}`);
      option.value = String(unit.id);
      $("unit-select").append(option);
    });
    if (state.unitId && visibleUnits().some((unit) => String(unit.id) === String(state.unitId))) $("unit-select").value = String(state.unitId);
  }
  function renderUnit() {
    const unit = currentUnit();
    state.reviewDirty = false;
    $("unit-review").hidden = !unit;
    $("units-empty").hidden = Boolean(unit);
    $("units-empty").textContent = state.unitFilter === "pending" ? "No notes are waiting for review." : "No reviewed notes yet. Approve or reject a pending note to see it here.";
    if (!unit) { renderReviewQueue(); syncControls(); return; }
    $("unit-select").value = String(unit.id);
    $("unit-meta").textContent = `${unit.kind || "text"} · ${unit.key || unit.id}`;
    $("original-content").textContent = unit.content || "";
    fillReview(unit.label ? { ...unit.label, content: unit.label.content ?? unit.content } : { content: unit.content, status: "pending", topics: [], note: "" });
    $("saved-review-panel").hidden = !unit.label;
    $("saved-review-content").textContent = unit.label?.content ?? "";
    $("saved-review-meta").textContent = unit.label ? [unit.label.status || "pending", (unit.label.topics || []).join(", "), unit.label.note].filter(Boolean).join(" · ") : "";
    // Never silently replace original text with a model suggestion.
    $("suggestion-panel").hidden = !unit.result;
    $("suggestion-content").textContent = unit.result?.content || "";
    $("suggestion-reason").textContent = unit.result ? [`Suggested topics: ${(unit.result.topics || []).join(", ") || "none"}`, `Status: ${unit.result.status || "pending"}`, unit.result.reason].filter(Boolean).join(" · ") : "";
    const approvedByModel = !unit.label && unit.result?.status === "approved";
    const topicNames = (unit.result?.topics || []).join(" + ");
    $("suggestion-summary").textContent = unit.label
      ? "Processing suggestion · admin review takes precedence"
      : approvedByModel ? `Automatically approved${topicNames ? ` · ${topicNames}` : ""}`
        : unit.result ? "Needs admin review · processing suggestion" : "Processing result";
    $("suggestion-help").textContent = unit.label
      ? "Your saved admin review controls whether this note is used. Using this older suggestion fills the editor but does not change the saved review until you save it."
      : approvedByModel
        ? "This cleaned text is already available to the assistant. Using the suggestion fills the manual review editor; saving that review changes the source and its approval status."
        : "This note is not used in answers until approved. Using the suggestion fills the editor; nothing is saved until you save your review.";
    $("previous-review").hidden = !unit.previous_label;
    $("previous-review").textContent = unit.previous_label ? `This note changed since an earlier review (${unit.previous_label.status || "pending"}). Review the current content again.${unit.previous_label.note ? ` Previous note: ${unit.previous_label.note}` : ""}` : "";
    renderReviewQueue();
    syncControls();
  }
  function renderSource(source, preserve = false, preferredUnitId = null) {
    const metadata = preserve && state.sourceDirty ? { title: $("edit-title").value, url: $("edit-url").value } : null;
    const review = preserve && state.reviewDirty ? captureReview() : null;
    const oldId = state.unitId;
    const sameSource = String(state.source?.id) === String(source.id);
    state.source = source;
    const requestedId = preferredUnitId ?? (sameSource ? oldId : null);
    const requested = (source.units || []).find((unit) => String(unit.id) === String(requestedId));
    const first = (source.units || []).find((unit) => reviewStatus(unit) === "pending") || source.units?.[0];
    state.unitId = requested?.id ?? first?.id ?? null;
    $("selection-empty").hidden = true;
    $("source-editor").hidden = false;
    $("selected-title").textContent = source.title || source.filename || "Untitled source";
    $("source-summary").textContent = [source.kind || "document", source.origin_path, `Revision ${source.revision}`, source.enabled === false ? "Inactive" : "Active", jobText(source.job)].filter(Boolean).join(" · ");
    $("edit-title").value = metadata?.title ?? source.title ?? "";
    $("edit-url").value = metadata?.url ?? source.url ?? "";
    $("edit-url-field").hidden = !source.url && source.kind !== "youtube";
    $("edit-url").required = !$("edit-url-field").hidden;
    $("replace-form").hidden = !$("edit-url-field").hidden;
    $("toggle-source").textContent = source.enabled === false ? "Activate source" : "Deactivate source";
    const selected = currentUnit();
    if (!selected) {
      state.unitFilter = units().some((unit) => reviewStatus(unit) === "pending") ? "pending" : "reviewed";
      state.unitId = visibleUnits()[0]?.id ?? null;
    } else if ((reviewStatus(selected) === "pending") !== (state.unitFilter === "pending")) {
      state.unitFilter = reviewStatus(selected) === "pending" ? "pending" : "reviewed";
    }
    renderUnitOptions();
    renderUnit();
    if (review && String(oldId) === String(state.unitId)) { fillReview(review); state.reviewDirty = true; }
    else if (review) {
      // Keep a vanished unit's draft visible until the administrator chooses another note.
      state.unitId = oldId;
      fillReview(review);
      state.reviewDirty = true;
      $("unit-review").hidden = false;
      $("units-empty").hidden = true;
      state.conflict = true;
      message("The note you were editing no longer exists in the latest source. Your draft is still in the editor; copy it before loading another note.", "warning");
    }
    state.sourceDirty = Boolean(metadata);
    renderList();
    updateRevisionNotice();
    syncControls();
  }
  async function selectSource(id, preserve = false, force = false, preferredUnitId = null) {
    if (state.busy || state.loading || (!preserve && !force && !discardAllowed())) return;
    state.loading = true;
    syncControls();
    try {
      const source = await api(`knowledge/sources/${encodeURIComponent(id)}`);
      state.conflict = false;
      renderSource(source, preserve, preferredUnitId);
      if (!state.conflict) message(preserve ? "Latest source loaded. Your edits are preserved. Compare the latest original and saved review before saving your changes." : "", preserve ? "warning" : "");
    } catch (error) { message(error.message, "error"); }
    finally { state.loading = false; syncControls(); }
  }
  async function action(work, success, sourceMutation = false) {
    if (state.busy || state.loading || !state.csrf) return;
    state.busy = true;
    syncControls();
    message("Saving your request…");
    try {
      await work();
      message(success, "success");
      await loadList();
    } catch (error) {
      if (error.status === 409 && sourceMutation) state.conflict = true;
      message(error.status === 409 && sourceMutation ? "This source has changed. Your edits are preserved. Load the latest source using the options in the editor." : error.message, "error");
    } finally { state.busy = false; syncControls(); }
  }
  async function freshSource(preserve = true) { renderSource(await api(sourcePath()), preserve); }
  function bindForm(id, handler) {
    $(id).addEventListener("submit", (event) => { event.preventDefault(); if (!state.busy && !state.loading && $(id).reportValidity()) handler(event); });
  }
  bindForm("upload-form", () => action(async () => {
    const body = new FormData();
    body.append("file", $("source-file").files[0]);
    await api("knowledge/sources/upload", { method: "POST", body });
    $("upload-form").reset();
  }, "Source uploaded. Processing continues in the background; select it from the library to review."));
  bindForm("youtube-form", () => action(async () => {
    await api("knowledge/sources", json("POST", { url: $("youtube-url").value.trim(), title: $("youtube-title").value.trim() }));
    $("youtube-form").reset();
  }, "Video added. Transcript acquisition and processing continue in the background."));
  bindForm("source-form", () => action(async () => {
    const body = { revision: state.source.revision, title: $("edit-title").value.trim() };
    if (!$("edit-url-field").hidden) body.url = $("edit-url").value.trim();
    await api(sourcePath(), json("PUT", body));
    state.sourceDirty = false;
    await freshSource();
  }, "Source details saved.", true));
  bindForm("replace-form", () => {
    if (unsaved() && !window.confirm("Replace this file? Save or copy any open review first. Changed notes will need review again.")) return;
    action(async () => {
      const body = new FormData();
      body.append("file", $("replacement-file").files[0]);
      body.append("revision", String(state.source.revision));
      await api(`${sourcePath()}/file`, { method: "PUT", body });
      $("replace-form").reset();
      await freshSource();
    }, "Replacement uploaded. Changed notes will need review again.", true);
  });
  bindForm("review-form", (event) => {
    if (!currentUnit()) { message("This note is no longer in the source. Copy your draft and select an existing note.", "error"); return; }
    if (event.submitter?.id === "approve-review") {
      $("review-status").value = "approved";
      state.reviewDirty = true;
      syncControls();
    }
    const savedStatus = $("review-status").value;
    const review = captureReview();
    if (savedStatus === "approved" && !review.topics.length) {
      state.reviewDirty = true;
      syncControls();
      $("topic-brewing").focus();
      message("Choose at least one topic before approving this note.", "error");
      return;
    }
    action(async () => {
      await api(`${sourcePath()}/labels/${encodeURIComponent(state.unitId)}`, json("PUT", { revision: state.source.revision, ...review }));
      state.reviewDirty = false;
      state.unitFilter = savedStatus === "pending" ? "pending" : "reviewed";
      await freshSource();
    }, "Review saved with the source. Approved notes will be indexed in the background.", true);
  });
  $("source-form").addEventListener("input", () => { state.sourceDirty = true; syncControls(); });
  $("review-form").addEventListener("input", () => { state.reviewDirty = true; syncControls(); });
  $("config-form").addEventListener("input", () => { state.configDirty = true; });
  $("config-form").addEventListener("change", () => { state.configDirty = true; updateModelAvailability(); });
  $("accept-suggestion").addEventListener("click", () => {
    const result = currentUnit()?.result;
    if (!result || (state.reviewDirty && !window.confirm("Replace the edited content and topics with this suggestion?"))) return;
    $("review-content").value = result.content ?? currentUnit().content ?? "";
    for (const topic of ["brewing", "tweaking"]) $(`topic-${topic}`).checked = (result.topics || []).includes(topic);
    state.reviewDirty = true;
    syncControls();
    $("review-content").focus();
  });
  function changeUnit(id) {
    if (state.reviewDirty && !window.confirm("Discard the unsaved review and open another note?")) { $("unit-select").value = String(state.unitId); return; }
    state.unitId = id;
    renderUnit();
  }
  function changeUnitFilter(filter) {
    if (filter === state.unitFilter) return;
    if (state.reviewDirty && !window.confirm("Discard the unsaved review and switch note queues?")) return;
    state.unitFilter = filter;
    const visible = visibleUnits();
    if (!visible.some((unit) => String(unit.id) === String(state.unitId))) state.unitId = visible[0]?.id ?? null;
    renderUnitOptions();
    renderUnit();
  }
  $("pending-tab").addEventListener("click", () => changeUnitFilter("pending"));
  $("reviewed-tab").addEventListener("click", () => changeUnitFilter("reviewed"));
  $("all-pending-tab").addEventListener("click", () => { state.reviewQueueFilter = "pending"; renderReviewQueue(); });
  $("all-reviewed-tab").addEventListener("click", () => { state.reviewQueueFilter = "reviewed"; renderReviewQueue(); });
  $("review-queue-search").addEventListener("input", () => { state.reviewQueueSearch = $("review-queue-search").value; renderReviewQueue(); });
  $("refresh-review-queue").addEventListener("click", loadReviewQueue);
  $("unit-select").addEventListener("change", () => changeUnit($("unit-select").value));
  for (const [id, offset] of [["previous-unit", -1], ["next-unit", 1]]) $(id).addEventListener("click", () => {
    const visible = visibleUnits();
    const index = visible.findIndex((unit) => String(unit.id) === String(state.unitId));
    if (visible[index + offset]) changeUnit(visible[index + offset].id);
  });
  $("refresh-source").addEventListener("click", () => selectSource(state.source.id));
  $("conflict-keep").addEventListener("click", () => selectSource(state.source.id, true));
  $("conflict-discard").addEventListener("click", () => selectSource(state.source.id));
  $("retry-source").addEventListener("click", () => retrySource(false));
  $("reprocess-source").addEventListener("click", () => retrySource(true));
  function retrySource(reprocess) {
    if (reprocess && !window.confirm("Reprocess this source? Provider usage may apply. Saved human labels are retained for matching notes.")) return;
    action(async () => {
      await api(`${sourcePath()}/retry`, json("POST", { revision: state.source.revision, reprocess }));
      await freshSource();
    }, reprocess ? "Source queued for reprocessing." : "Unfinished work queued for retry.", true);
  }
  $("toggle-source").addEventListener("click", () => action(async () => {
    await api(sourcePath(), json("PUT", { revision: state.source.revision, enabled: state.source.enabled === false }));
    await freshSource();
  }, "Source availability updated. The background worker will update the search index.", true));
  for (const [id, reprocess] of [["rebuild-reuse", false], ["rebuild-reprocess", true]]) $(id).addEventListener("click", () => {
    if (reprocess && !window.confirm("Reprocess all enabled sources and rebuild the index? This can use paid providers. Matching human labels are retained.")) return;
    action(async () => { await api("knowledge/rebuild", json("POST", { reprocess })); }, reprocess ? "Full reprocessing and rebuild requested." : "Rebuild requested using saved processing and labels.");
  });
  bindForm("config-form", () => action(async () => {
    const languages = $("languages").value.split(",").map((value) => value.trim()).filter(Boolean);
    if (!languages.length) throw new Error("Enter at least one transcript language code.");
    const custom = $("processing-provider").value === "openai_compatible";
    const body = { text_model: (custom && $("manual-text-model").value.trim()) || $("text-model").value.trim(), video_model: (custom && $("manual-video-model").value.trim()) || $("video-model").value.trim(), languages,
      provider: $("processing-provider").value, base_url: custom ? $("processing-base-url").value.trim() : "",
      response_format: custom ? $("processing-response-format").value : "json_schema", max_output_tokens: custom ? Number($("processing-max-tokens").value) : 8000,
      vpn_enabled: custom && $("processing-vpn-enabled").checked, clear_api_key: $("processing-clear-key").checked };
    if (custom && $("processing-api-key").value) body.api_key = $("processing-api-key").value;
    await api("knowledge/config", json("PUT", body));
    $("processing-api-key").value = "";
    $("processing-clear-key").checked = false;
    state.configDirty = false;
    state.models = null;
    await loadConfig();
    await loadModels();
  }, "Processing preferences saved. Changed settings queue existing sources for processing; provider usage may apply."));
  async function loadConfig() {
    if (state.configDirty) return;
    const config = await api("knowledge/config");
    if (state.configDirty) return;
    $("processing-provider").value = config.provider || "openrouter";
    $("processing-base-url").value = config.base_url || "";
    $("processing-response-format").value = config.response_format || "json_schema";
    $("processing-max-tokens").value = String(config.max_output_tokens || 8000);
    $("processing-vpn-enabled").checked = Boolean(config.vpn_enabled);
    $("processing-key-status").textContent = config.api_key_set ? "A key is saved. Leave blank to keep it. Changing the endpoint removes the previous key." : "No custom API key is saved.";
    $("manual-text-model").value = "";
    $("manual-video-model").value = "";
    updateProviderFields();
    renderModels({ text: config.text_model || "", video: config.video_model || "" });
    $("languages").value = (config.languages || []).join(", ");
    state.configLoaded = true;
  }
  function updateProviderFields() {
    const custom = $("processing-provider").value === "openai_compatible";
    $("custom-provider-fields").hidden = !custom;
    $("manual-model-fields").hidden = !custom;
    $("processing-base-url").required = custom;
  }
  $("processing-provider").addEventListener("change", () => {
    updateProviderFields();
    state.models = null;
    renderModels({ text: "", video: "" });
    $("manual-text-model").value = "";
    $("manual-video-model").value = "";
    $("processing-model-status").textContent = "Save the provider settings, then refresh its model list or enter a manual model ID.";
  });
  $("test-processing-connection").addEventListener("click", () => action(async () => {
    if (state.configDirty) throw new Error("Save processing preferences before testing the connection.");
    const result = await api("knowledge/connection", { method: "POST" });
    $("processing-connection-status").textContent = result.message || `Connection successful. ${result.model_count ?? 0} models reported.`;
  }, "Saved API connection tested. No generation request was sent."));
  function renderVpn(status) {
    $("vpn-status").textContent = [status.connected ? "Connected" : status.status || "Disconnected", status.profile_name, status.credentials_set ? "Credentials saved" : "", status.error].filter(Boolean).join(" · ");
    $("vpn-status").className = `notice${status.error ? " notice--error" : status.connected ? " notice--success" : ""}`;
  }
  async function loadVpn() {
    try { renderVpn(await api("knowledge/vpn")); }
    catch (error) { $("vpn-status").textContent = `VPN status unavailable: ${error.message}`; }
  }
  bindForm("vpn-profile-form", () => action(async () => {
    const body = new FormData();
    body.append("file", $("vpn-profile").files[0]);
    body.append("username", $("vpn-username").value);
    body.append("password", $("vpn-password").value);
    renderVpn(await api("knowledge/vpn/profile", { method: "POST", body }));
    $("vpn-profile-form").reset();
  }, "VPN profile saved. Connect VPN to start the tunnel."));
  for (const operation of ["connect", "disconnect"]) $(`vpn-${operation}`).addEventListener("click", () => action(async () => {
    renderVpn(await api(`knowledge/vpn/${operation}`, { method: "POST" }));
  }, operation === "connect" ? "VPN connection requested. Status updates automatically." : "VPN disconnection requested."));
  $("vpn-refresh").addEventListener("click", loadVpn);
  function updateModelAvailability() {
    for (const kind of ["text", "video"]) {
      const selected = $(`${kind}-model`).value;
      const unavailable = selected && !state.models?.[`${kind}_models`]?.some((model) => model.id === selected);
      $(`${kind}-model-availability`).hidden = !unavailable;
      $(`${kind}-model-availability`).textContent = unavailable ? ($("processing-provider").value === "openai_compatible" ? `${selected} is not listed by this API. The exact ID will be used; verify that your server supports it.` : `${selected} is unavailable in the current catalog. Your selection is retained; refresh the list or choose another model.`) : "";
    }
  }
  function formatModelPrice(value) {
    if ((typeof value !== "string" && typeof value !== "number") || String(value).trim() === "") return "unavailable";
    const price = Number(value) * 1000000;
    if (!Number.isFinite(price) || price < 0) return "unavailable";
    if (price === 0 && typeof value === "string" && /[1-9]/.test(value.split(/[eE]/)[0])) return "unavailable";
    if (price > 0 && price < 0.000001) return "<$0.000001";
    return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 6 }).format(price);
  }
  function renderModels(selected = { text: $("text-model").value, video: $("video-model").value }) {
    for (const kind of ["text", "video"]) {
      const select = $(`${kind}-model`);
      const models = state.models?.[`${kind}_models`] || [];
      select.replaceChildren();
      const empty = element("option", "", kind === "text" ? "Local cleaning & manual review" : "Disabled — transcripts & subtitles only");
      empty.value = "";
      select.append(empty);
      for (const model of models) {
        const name = model.name === model.id ? model.id : `${model.name} · ${model.id}`;
        const prices = `Input ${formatModelPrice(model.pricing?.prompt)} / output ${formatModelPrice(model.pricing?.completion)} per 1M tokens`;
        const option = element("option", "", `${name} · ${prices}`);
        option.value = model.id;
        select.append(option);
      }
      if (selected[kind] && !models.some((model) => model.id === selected[kind])) {
        const retained = element("option", "", `${selected[kind]} · ${$("processing-provider").value === "openai_compatible" ? "manual ID (not listed)" : "unavailable (selection retained)"}`);
        retained.value = selected[kind];
        select.append(retained);
      }
      select.value = selected[kind];
    }
    updateModelAvailability();
  }
  async function loadModels() {
    if (!state.csrf || state.modelsLoading) return;
    state.modelsLoading = true;
    $("processing-model-status").textContent = "Refreshing available processing models…";
    $("processing-model-status").className = "field-help";
    syncControls();
    try {
      const catalog = await api("knowledge/models");
      if (!["text_models", "video_models"].every((key) => Array.isArray(catalog?.[key]) && catalog[key].every((model) => typeof model?.id === "string" && model.id && typeof model.name === "string"))) throw new Error("The model list could not be read. Refresh to retry.");
      state.models = catalog;
      // Read selections when the response arrives so edits made during a refresh survive.
      renderModels();
      $("processing-model-status").textContent = `${catalog.text_models.length} text models · ${catalog.video_models.length} video models. ${catalog.message || "No model is selected automatically."}`;
    } catch (error) {
      $("processing-model-status").textContent = `${error.message} Existing choices and saved selections are kept. Refresh the model list to retry.`;
      $("processing-model-status").className = "field-help is-error";
    } finally { state.modelsLoading = false; syncControls(); }
  }
  $("refresh-processing-models").addEventListener("click", loadModels);
  $("logout").addEventListener("click", () => {
    if ((unsaved() || state.configDirty) && !window.confirm("Sign out and discard unsaved changes?")) return;
    action(async () => { await api("logout", { method: "POST" }); state.sourceDirty = false; state.reviewDirty = false; state.configDirty = false; redirect(); }, "Signed out.");
  });
  $("retry-load").addEventListener("click", initialize);
  window.addEventListener("beforeunload", (event) => { if (unsaved() || state.configDirty) { event.preventDefault(); event.returnValue = ""; } });
  window.addEventListener("pagehide", () => clearTimeout(state.timer));
  window.addEventListener("pageshow", (event) => { if (event.persisted) initialize(); });
  async function initialize() {
    if (state.loading || state.busy) return;
    state.loading = true;
    clearTimeout(state.timer);
    $("retry-load").hidden = true;
    syncControls();
    try {
      const session = await api("session");
      if (!session?.authenticated || !session.csrf_token) { redirect(); return; }
      state.csrf = session.csrf_token;
      const results = await Promise.allSettled([loadList(), loadConfig(), loadModels(), loadVpn()]);
      const failed = results.find((result) => result.status === "rejected");
      if (failed) throw failed.reason;
      message("");
    } catch (error) { message(error.message, "error"); $("retry-load").hidden = false; }
    finally { state.loading = false; syncControls(); schedulePoll(); }
  }
  initialize();
})();
