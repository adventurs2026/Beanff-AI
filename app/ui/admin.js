(() => {
  "use strict";
  const form = document.querySelector("#settings-form");
  const fields = document.querySelector("#settings-fields");
  const apply = document.querySelector("#apply-settings");
  const pageMessage = document.querySelector("#page-message");
  const retrySettings = document.querySelector("#retry-settings");
  const modelField = document.querySelector("#embedding-model-field");
  const modelSelect = document.querySelector("#embedding-model");
  const modelStatus = document.querySelector("#model-status");
  const refreshModels = document.querySelector("#refresh-models");
  const logout = document.querySelector("#logout");
  const retryStatus = document.querySelector("#retry-status");
  const state = { csrf: "", settings: null, models: new Map(), loadingModels: false, catalogError: "", saving: false, loading: false, pollTimer: null, polling: false, statusUncertain: false };

  function showMessage(message, kind = "") {
    pageMessage.textContent = message;
    pageMessage.className = `notice${kind ? ` notice--${kind}` : ""}`;
    pageMessage.hidden = !message;
  }

  function redirectToLogin() {
    state.csrf = "";
    clearTimeout(state.pollTimer);
    fields.disabled = true;
    apply.disabled = true;
    window.location.replace("/admin/login");
  }

  async function api(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch(`/api/v1/admin/${path}`, {
        ...options, credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.method && options.method !== "GET" ? { "X-CSRF-Token": state.csrf } : {}), ...options.headers },
      });
      if (response.status === 401) {
        redirectToLogin();
        throw new Error("Your admin session has expired. Sign in again.");
      }
      let payload;
      try { payload = await response.json(); } catch (_) { payload = null; }
      if (!response.ok) {
        const detail = payload && payload.error && typeof payload.error.message === "string" ? payload.error.message : payload && typeof payload.detail === "string" ? payload.detail : response.status === 409 ? "The settings changed in another session. Load the latest settings before applying your changes." : "The server could not complete the request. Try again.";
        const error = new Error(detail);
        error.status = response.status;
        throw error;
      }
      return payload;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The server took too long to respond. Check your connection and try again.");
      throw error;
    } finally {
      clearTimeout(timeout);
    }
  }

  function selectedMode() {
    return form.querySelector('input[name="embedding_mode"]:checked').value;
  }

  function indexing() {
    return state.settings && state.settings.update.state === "indexing";
  }

  function syncControls() {
    const unavailable = !state.csrf || !state.settings || state.loading || state.saving || indexing() || state.statusUncertain;
    fields.disabled = Boolean(unavailable);
    apply.disabled = Boolean(unavailable || (selectedMode() === "openrouter" && (!state.settings.openrouter_configured || !modelSelect.value)));
    apply.textContent = state.saving ? "Applying settings…" : indexing() ? "Updating embeddings…" : "Apply settings ↗";
    refreshModels.disabled = state.loadingModels || Boolean(unavailable);
    modelSelect.disabled = state.loadingModels || Boolean(unavailable);
    modelSelect.required = selectedMode() === "openrouter";
    logout.disabled = !state.csrf || state.saving;
    modelField.hidden = selectedMode() !== "openrouter";
    document.querySelector("#keyword-note").hidden = selectedMode() !== "keyword";
    document.querySelector("#key-required").hidden = !state.settings || state.settings.openrouter_configured;
    document.querySelector("#save-note").textContent = indexing() ? "An embedding update is in progress." : state.statusUncertain ? "Check the server status before making another change." : "Settings are stored on this server.";
  }

  function priceLabel(value) {
    if (value === null || value === undefined || String(value).trim() === "") return "price unavailable";
    const price = Number(value);
    if (!Number.isFinite(price) || price < 0) return "price unavailable";
    if (price > 0 && price < 0.000001) return "<$0.000001 / 1M tokens";
    return `${new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 6 }).format(price)} / 1M tokens`;
  }

  function renderModels(selected = modelSelect.value || (state.settings && state.settings.values.embedding_model) || "") {
    const models = [...state.models.values()].sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
    const options = [new Option("Choose an embedding model…", "")];
    if (selected && !state.models.has(selected)) options.push(new Option(`${selected} · current selection (not in the list)`, selected));
    models.forEach((model) => options.push(new Option(`${model.name} (${model.id}) · ${priceLabel(model.price_per_million)}`, model.id)));
    modelSelect.replaceChildren(...options);
    modelSelect.value = selected;
    updateModelStatus();
  }

  function updateModelStatus() {
    modelStatus.classList.toggle("is-error", Boolean(state.catalogError));
    if (state.loadingModels) {
      modelStatus.textContent = "Loading available embedding models…";
    } else if (state.catalogError) {
      modelStatus.textContent = `${state.catalogError} Your selection has been kept. Use Refresh list to try again.`;
    } else if (modelSelect.value && !state.models.has(modelSelect.value)) {
      modelStatus.textContent = "This saved model is not in the current list. It stays selected; choose a different model only if you want to change it.";
    } else {
      const model = state.models.get(modelSelect.value);
      modelStatus.textContent = model && Number.isFinite(model.context_length) && model.context_length > 0 ? `${model.id} · ${new Intl.NumberFormat("en-US").format(model.context_length)} token context.` : model ? model.id : "Choose a model explicitly. No model is selected for you.";
    }
  }

  async function loadModels() {
    if (state.loadingModels || !state.csrf) return;
    state.loadingModels = true;
    state.catalogError = "";
    syncControls();
    updateModelStatus();
    try {
      const payload = await api("embedding-models");
      if (!payload || !Array.isArray(payload.data)) throw new Error("The model list returned an unreadable response.");
      const models = payload.data.filter((model) => model && typeof model.id === "string" && model.id.trim() && typeof model.name === "string");
      if (!models.length) throw new Error("No embedding models were returned.");
      state.models = new Map(models.map((model) => [model.id, model]));
      renderModels();
    } catch (error) {
      state.catalogError = error instanceof Error ? error.message : "The embedding model list is unavailable.";
      // Keep both the user's current choice and the last usable list on failure.
    } finally {
      state.loadingModels = false;
      updateModelStatus();
      syncControls();
    }
  }

  function renderActive(settings) {
    const active = settings.active_embedding || {};
    const modeNames = { existing: "Server embedding", keyword: "Keyword search only", openrouter: "OpenRouter embedding" };
    document.querySelector("#active-mode").textContent = modeNames[active.mode] || active.mode || "Server embedding";
    document.querySelector("#active-model").textContent = active.model || active.name || (active.mode === "keyword" ? "No embedding model" : "Server configured");
    document.querySelector("#active-dimensions").textContent = active.dimensions ? new Intl.NumberFormat("en-US").format(active.dimensions) : "Not applicable";
    document.querySelector("#provider-status").textContent = settings.openrouter_configured ? "Configured on the server" : "Set OPENROUTER_API_KEY on the server.";
    document.querySelector("#provider-dot").classList.toggle("is-configured", settings.openrouter_configured);
    const update = settings.update;
    const panel = document.querySelector("#update-panel");
    panel.classList.toggle("is-indexing", update.state === "indexing");
    panel.classList.toggle("is-failed", update.state === "failed");
    document.querySelector("#update-label").textContent = update.state === "indexing" ? "Updating embeddings" : update.state === "failed" ? "Update failed" : "Ready to serve";
    document.querySelector("#update-message").textContent = update.message || (update.state === "indexing" ? "The knowledge embeddings are being rebuilt. This page checks progress automatically." : update.state === "failed" ? "The update could not finish. Review your selection and apply the settings again." : "The active settings are ready for new requests.");
    const task = document.querySelector("#update-task");
    task.hidden = update.task_uid === null || update.task_uid === undefined || update.task_uid === "";
    task.textContent = task.hidden ? "" : `Update reference: ${update.task_uid}`;
  }

  function acceptSettings(settings, fillForm = true) {
    if (!settings || !Number.isInteger(settings.revision) || !settings.values || !settings.update || !["idle", "indexing", "failed"].includes(settings.update.state)) throw new Error("The server returned unreadable settings. Try loading them again.");
    state.settings = settings;
    state.statusUncertain = false;
    retryStatus.hidden = true;
    if (fillForm) {
      const values = settings.values;
      form.querySelectorAll('input[name="embedding_mode"]').forEach((radio) => { radio.checked = radio.value === values.embedding_mode; });
      document.querySelector("#semantic-ratio").value = values.search_semantic_ratio;
      document.querySelector("#top-k").value = values.assistant_top_k;
      document.querySelector("#temperature").value = values.chat_temperature;
      document.querySelector("#timeout").value = values.chat_timeout_seconds;
      renderModels(values.embedding_model || "");
    }
    renderActive(settings);
    syncControls();
    clearTimeout(state.pollTimer);
    if (indexing()) state.pollTimer = setTimeout(pollStatus, 2500);
  }

  async function pollStatus() {
    if (state.polling || !state.csrf) return;
    clearTimeout(state.pollTimer);
    state.polling = true;
    retryStatus.disabled = true;
    const wasIndexing = indexing();
    try {
      const settings = await api("settings/status");
      acceptSettings(settings);
      if (settings.update.state === "failed") showMessage(settings.update.message || "The embedding update failed. Check the active recipe before trying again.", "error");
      else if (wasIndexing && !indexing()) showMessage("The embedding update is complete. The active recipe is ready for new requests.", "success");
      else if (!indexing()) showMessage("Server status checked. You can apply settings again.");
    } catch (error) {
      state.statusUncertain = true;
      showMessage(`${error.message || "Could not check the update status."} The last confirmed active embedding is shown.`, "error");
      retryStatus.hidden = false;
      syncControls();
      // A failed check does not mean the server stopped indexing.
      if (state.csrf) state.pollTimer = setTimeout(pollStatus, 10000);
    } finally {
      state.polling = false;
      retryStatus.disabled = false;
    }
  }

  async function loadSettings() {
    if (state.loading || state.saving) return;
    state.loading = true;
    retrySettings.hidden = true;
    syncControls();
    try {
      acceptSettings(await api("settings"));
      showMessage(indexing() ? "An embedding update is running. Settings can be changed when it finishes." : state.settings.update.state === "failed" ? state.settings.update.message || "The last embedding update failed. Review the active recipe and try again." : "", state.settings.update.state === "failed" ? "error" : "");
    } catch (error) {
      showMessage(error.message || "Could not load settings. Try again.", "error");
      retrySettings.hidden = false;
    } finally {
      state.loading = false;
      syncControls();
    }
  }

  form.addEventListener("change", () => { updateModelStatus(); syncControls(); });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (apply.disabled || !state.settings || !form.reportValidity()) return;
    const values = {
      revision: state.settings.revision,
      embedding_mode: selectedMode(),
      embedding_model: modelSelect.value,
      search_semantic_ratio: Number(document.querySelector("#semantic-ratio").value),
      assistant_top_k: Number(document.querySelector("#top-k").value),
      chat_temperature: Number(document.querySelector("#temperature").value),
      chat_timeout_seconds: Number(document.querySelector("#timeout").value),
    };
    state.saving = true;
    syncControls();
    showMessage("Applying your settings…");
    try {
      acceptSettings(await api("settings", { method: "PUT", body: JSON.stringify(values) }));
      showMessage(indexing() ? "Settings accepted. The knowledge embeddings are being rebuilt; progress appears in the active recipe." : state.settings.update.state === "failed" ? state.settings.update.message || "The embedding update failed." : "Settings applied. New assistant requests will use these values.", state.settings.update.state === "failed" ? "error" : indexing() ? "" : "success");
    } catch (error) {
      showMessage(error.message || "Could not apply the settings. Try again.", "error");
      if (error.status === 409) {
        state.statusUncertain = true;
        retrySettings.hidden = false;
      } else if (!error.status || error.status >= 500) {
        // The write may have reached the server. Verify it before permitting a repeat.
        state.statusUncertain = true;
        retryStatus.hidden = false;
        if (state.csrf) state.pollTimer = setTimeout(pollStatus, 2500);
      }
    } finally {
      state.saving = false;
      syncControls();
    }
  });

  logout.addEventListener("click", async () => {
    logout.disabled = true;
    try { await api("logout", { method: "POST" }); redirectToLogin(); }
    catch (error) { showMessage(error.message || "Could not sign out. Try again.", "error"); syncControls(); }
  });
  refreshModels.addEventListener("click", loadModels);
  retryStatus.addEventListener("click", pollStatus);
  retrySettings.addEventListener("click", () => state.csrf ? loadSettings() : initialize());
  window.addEventListener("pagehide", () => clearTimeout(state.pollTimer));
  window.addEventListener("pageshow", (event) => { if (event.persisted) initialize(); });

  async function initialize() {
    state.csrf = "";
    syncControls();
    retrySettings.hidden = true;
    showMessage("Checking your admin session…");
    try {
      const session = await api("session");
      if (!session || !session.authenticated || typeof session.csrf_token !== "string" || !session.csrf_token) { redirectToLogin(); return; }
      state.csrf = session.csrf_token;
      await Promise.all([loadSettings(), loadModels()]);
    } catch (error) {
      showMessage(error.message || "Could not check your admin session. Try again.", "error");
      retrySettings.hidden = false;
    }
    syncControls();
  }
  initialize();
})();
