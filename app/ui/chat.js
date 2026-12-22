(() => {
  const MAX_HISTORY_MESSAGES = 12;
  const MODEL_CATALOG_URL = "https://openrouter.ai/api/v1/models";
  const MODEL_REQUIRED_MESSAGE = "No chat model is selected. Please contact customer service for help.";
  const suggestions = [
    { type: "Start here", label: "A first pour-over", note: "A calm recipe, one pour at a time.", icon: "dripper", question: "Give me a simple pour-over recipe for a beginner." },
    { type: "Troubleshoot", label: "Too sharp or sour?", note: "Read the cup and choose one adjustment.", icon: "taste", question: "My pour-over tastes thin and sour. What should I adjust first?" },
    { type: "Learn the why", label: "The bloom", note: "What happens in those first seconds?", icon: "bloom", question: "What does blooming do when brewing coffee, and when does it matter?" },
    { type: "Your setup", label: "Use what I have", note: "Build a brew around your equipment.", icon: "kettle", question: "Help me choose a brewing method using the equipment I have at home." },
  ];

  const state = {
    history: [],
    busy: false,
    models: new Map(),
    loadingModels: false,
    csrfToken: "",
  };

  const welcomePanel = document.querySelector("#welcome-panel");
  const suggestionGrid = document.querySelector("#suggestion-grid");
  const conversation = document.querySelector("#conversation");
  const form = document.querySelector("#chat-form");
  const input = document.querySelector("#question-input");
  const sendButton = document.querySelector("#send-button");
  const newChatButton = document.querySelector("#new-chat");
  const status = document.querySelector("#request-status");
  const modelSelect = document.querySelector("#chat-model");
  const modelStatus = document.querySelector("#model-status");
  const refreshModelsButton = document.querySelector("#refresh-models");
  const logoutButton = document.querySelector("#logout");

  function selectedModel() {
    return state.models.has(modelSelect.value) ? modelSelect.value : "";
  }

  function formatModelPrice(value) {
    if ((typeof value !== "string" && typeof value !== "number") || String(value).trim() === "") return "unavailable";
    const price = Number(value) * 1000000;
    if (!Number.isFinite(price) || price < 0) return "unavailable";
    if (price === 0 && typeof value === "string" && /[1-9]/.test(value.split(/[eE]/)[0])) return "unavailable";
    if (price > 0 && price < 0.000001) return "<$0.000001";
    return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 6 }).format(price);
  }

  function catalogModels(payload) {
    if (!isRecord(payload) || !Array.isArray(payload.data)) return [];
    const models = new Map();
    payload.data.forEach((model) => {
      if (!isRecord(model) || typeof model.id !== "string"
        || model.id.length > 200 || !/^[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9][A-Za-z0-9._:-]*$/.test(model.id)
        || /^openrouter\//i.test(model.id)) return;
      if (!Array.isArray(model.supported_parameters)
        || !model.supported_parameters.includes("tools") || !model.supported_parameters.includes("tool_choice")) return;
      const architecture = model.architecture;
      if (!isRecord(architecture) || !Array.isArray(architecture.input_modalities)
        || !Array.isArray(architecture.output_modalities)
        || !architecture.input_modalities.includes("text")
        || architecture.output_modalities.length !== 1 || architecture.output_modalities[0] !== "text") return;
      const modalities = [...architecture.input_modalities, ...architecture.output_modalities];
      const type = modalities.some((modality) => modality !== "text") ? "Multimodal" : "Text";
      const pricing = isRecord(model.pricing) ? model.pricing : {};
      const prices = `Input ${formatModelPrice(pricing.prompt)} / output ${formatModelPrice(pricing.completion)} per 1M tokens`;
      const name = typeof model.name === "string" && model.name.trim() ? model.name.trim() : model.id;
      const price = formatModelPrice(pricing.prompt) === "unavailable" || formatModelPrice(pricing.completion) === "unavailable"
        ? Infinity : Number(pricing.prompt) + Number(pricing.completion);
      models.set(model.id, { id: model.id, price, label: `${name} (${model.id}) · ${type}; tools · ${prices}` });
    });
    return [...models.values()].sort((left, right) => (left.price - right.price) || left.label.localeCompare(right.label) || left.id.localeCompare(right.id));
  }

  async function loadModels() {
    if (state.loadingModels || state.busy || !state.csrfToken) return;
    const previousModel = selectedModel();
    state.loadingModels = true;
    state.models.clear();
    modelSelect.replaceChildren(new Option("Loading models…", ""));
    modelStatus.textContent = "Loading available chat models…";
    setBusy(false);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(MODEL_CATALOG_URL, { headers: { Accept: "application/json" }, credentials: "omit", cache: "no-store", signal: controller.signal });
      if (!response.ok) throw new Error("Model catalog unavailable");
      const models = catalogModels(await response.json());
      if (!models.length) throw new Error("No chat models available");
      state.models = new Map(models.map((model) => [model.id, model]));
      modelSelect.replaceChildren(new Option("Choose a model…", ""), ...models.map((model) => new Option(model.label, model.id)));
      // Preserve only an explicit choice that still exists; never select a substitute.
      modelSelect.value = state.models.has(previousModel) ? previousModel : "";
      modelStatus.textContent = previousModel && !selectedModel()
        ? "The selected model is no longer available. Please contact customer service."
        : selectedModel()
          ? "Prices are in USD per million tokens; actual charges may vary."
          : "Choose a model to start, or contact customer service for help. Prices are in USD per million tokens.";
    } catch (_) {
      modelSelect.replaceChildren(new Option("Models unavailable", ""));
      modelStatus.textContent = "Chat models are unavailable. Please contact customer service.";
    } finally {
      clearTimeout(timeout);
      state.loadingModels = false;
      setBusy(false);
    }
  }

  function createPromptIcon(name) {
    const svgNamespace = "http://www.w3.org/2000/svg";
    const shapes = {
      dripper: [
        ["path", { d: "M5 5h14l-4 11H9L5 5Z" }],
        ["path", { d: "M9 16 7 20h10l-2-4M8 8h8M10 11h4" }],
      ],
      taste: [
        ["circle", { cx: "12", cy: "12", r: "8" }],
        ["path", { d: "M12 4v16M4.5 9h15M4.5 15h15" }],
        ["circle", { cx: "12", cy: "12", r: "2.1" }],
      ],
      bloom: [
        ["circle", { cx: "12", cy: "12", r: "8.5" }],
        ["circle", { cx: "12", cy: "12", r: "5.4" }],
        ["circle", { cx: "12", cy: "12", r: "2" }],
      ],
      kettle: [
        ["path", { d: "M6 10h11v7a4 4 0 0 1-4 4h-3a4 4 0 0 1-4-4v-7ZM17 12l3-3M8 7h7M10 4h4" }],
        ["path", { d: "M6 13H4a2 2 0 0 0 0 4h2" }],
      ],
    };
    const icon = document.createElementNS(svgNamespace, "svg");
    icon.setAttribute("class", "suggestion-card__icon");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("aria-hidden", "true");
    (shapes[name] || shapes.bloom).forEach(([tag, attributes]) => {
      const shape = document.createElementNS(svgNamespace, tag);
      Object.entries(attributes).forEach(([key, value]) => shape.setAttribute(key, value));
      icon.append(shape);
    });
    return icon;
  }

  function renderSuggestions() {
    const fragment = document.createDocumentFragment();
    suggestions.forEach((suggestion) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "suggestion-card";
      button.setAttribute("aria-label", `${suggestion.label}: ${suggestion.question}`);

      const head = document.createElement("span");
      head.className = "suggestion-card__head";

      const type = document.createElement("span");
      type.className = "suggestion-card__type";
      type.textContent = suggestion.type;
      head.append(type, createPromptIcon(suggestion.icon));

      const label = document.createElement("span");
      label.className = "suggestion-card__label";
      label.textContent = suggestion.label;

      const note = document.createElement("span");
      note.className = "suggestion-card__note";
      note.textContent = suggestion.note;

      const arrow = document.createElement("span");
      arrow.className = "suggestion-card__arrow";
      arrow.setAttribute("aria-hidden", "true");
      arrow.textContent = "↗ Begin";
      button.append(head, label, note, arrow);
      button.addEventListener("click", () => sendQuestion(suggestion.question));
      fragment.append(button);
    });
    suggestionGrid.replaceChildren(fragment);
  }

  function makeMessage(role, content, className = "") {
    const message = document.createElement("article");
    message.className = `message message--${role}${className ? ` ${className}` : ""}`;
    const label = document.createElement("span");
    label.className = "message__label";
    label.textContent = role === "user" ? "You" : role === "error" ? "Couldn’t reach Beanff Buddy" : "Beanff Buddy";
    const bubble = document.createElement("div");
    bubble.className = "message__bubble";
    bubble.textContent = content;
    message.append(label, bubble);
    return { message, bubble };
  }

  function appendUserMessage(question) {
    const { message } = makeMessage("user", question);
    conversation.append(message);
    revealConversation();
    scrollConversation();
  }

  function appendErrorMessage(question, errorMessage) {
    const { message } = makeMessage("error", errorMessage, "message--error");
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "message__retry";
    retry.textContent = "Try again";
    retry.addEventListener("click", () => sendQuestion(question, { retryNode: message }));
    message.append(retry);
    conversation.append(message);
    revealConversation();
    scrollConversation();
  }

  function revealConversation() {
    welcomePanel.hidden = true;
    conversation.hidden = false;
    newChatButton.disabled = false;
  }

  function scrollConversation() {
    requestAnimationFrame(() => { conversation.scrollTop = conversation.scrollHeight; });
  }

  function resizeInput() {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 150)}px`;
    sendButton.disabled = state.busy || !state.csrfToken || !input.value.trim() || !selectedModel();
  }

  function setBusy(busy) {
    state.busy = busy;
    input.disabled = busy || !state.csrfToken;
    sendButton.disabled = busy || !state.csrfToken || !input.value.trim() || !selectedModel();
    modelSelect.disabled = busy || !state.csrfToken || state.loadingModels || !state.models.size;
    refreshModelsButton.disabled = busy || state.loadingModels;
    newChatButton.disabled = busy || !state.csrfToken || conversation.hidden;
    logoutButton.disabled = busy || !state.csrfToken;
    suggestionGrid.querySelectorAll("button").forEach((button) => { button.disabled = busy || !state.csrfToken || !selectedModel(); });
    conversation.querySelectorAll(".message__retry").forEach((retry) => { retry.disabled = busy || !state.csrfToken || !selectedModel(); });
    status.textContent = busy ? "Thinking through the brew…" : "";
  }

  function isRecord(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  function eventStreamError(payload) {
    const message = isRecord(payload) && typeof payload.message === "string"
      ? payload.message
      : "Beanff Buddy couldn’t answer just now. Please try again.";
    return new Error(message);
  }

  async function readAnswerStream(response, onDelta) {
    if (!response.body || typeof response.body.getReader !== "function") {
      throw new Error("This browser can’t read the assistant’s streamed response.");
    }
    if (!/^text\/event-stream(?:\s*;|$)/i.test(response.headers.get("Content-Type") || "")) {
      throw new Error("Beanff Buddy returned an unreadable response. Please try again.");
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let line = "";
    let afterCR = false;
    let eventName = "";
    let dataLines = [];
    let completedPayload = null;
    let complete = false;

    function dispatchFrame() {
      if (!dataLines.length) {
        eventName = "";
        dataLines = [];
        return;
      }

      const name = eventName;
      const data = dataLines.join("\n");
      eventName = "";
      dataLines = [];
      if (!["delta", "complete", "error"].includes(name)) return;

      let payload;
      try {
        payload = JSON.parse(data);
      } catch (_) {
        throw new Error("Beanff Buddy returned an unreadable response. Please try again.");
      }
      if (!isRecord(payload)) {
        throw new Error("Beanff Buddy returned an unreadable response. Please try again.");
      }

      if (name === "delta") {
        if (typeof payload.text !== "string") {
          throw new Error("Beanff Buddy returned an unreadable response. Please try again.");
        }
        onDelta(payload.text);
        return;
      }
      if (name === "error") throw eventStreamError(payload);
      if (typeof payload.answer !== "string" || !payload.answer.trim()
        || !Array.isArray(payload.citations)
        || !(payload.follow_up_question == null || typeof payload.follow_up_question === "string")) {
        throw new Error("Beanff Buddy returned an unreadable response. Please try again.");
      }
      completedPayload = payload;
      complete = true;
    }

    function readLine() {
      const current = line;
      line = "";
      if (current === "") {
        dispatchFrame();
        return;
      }
      if (current.startsWith(":")) return;
      const separator = current.indexOf(":");
      const field = separator === -1 ? current : current.slice(0, separator);
      let value = separator === -1 ? "" : current.slice(separator + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") eventName = value;
      if (field === "data") dataLines.push(value);
    }

    function consume(text) {
      for (const character of text) {
        if (afterCR) {
          afterCR = false;
          if (character === "\n") continue;
        }
        if (character === "\r") {
          readLine();
          afterCR = true;
        } else if (character === "\n") {
          readLine();
        } else {
          line += character;
        }
        if (complete) return;
      }
    }

    try {
      while (!complete) {
        const { value, done } = await reader.read();
        if (done) {
          consume(decoder.decode());
          if (line || eventName || dataLines.length) readLine();
          if (eventName || dataLines.length) readLine();
          break;
        }
        consume(decoder.decode(value, { stream: true }));
      }
    } finally {
      try { await reader.cancel(); } catch (_) { /* Stream may already be closed. */ }
      reader.releaseLock();
    }

    if (!completedPayload) {
      throw new Error("Beanff Buddy’s reply ended before it was complete. Please try again.");
    }
    return completedPayload;
  }

  async function getAnswer(question, model, onDelta) {
    const response = await fetch("/api/v1/assistant/chat/ui/stream", {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "text/event-stream", "Content-Type": "application/json", "X-CSRF-Token": state.csrfToken },
      body: JSON.stringify({
        question,
        model,
        locale: navigator.language || "en",
        history: state.history.slice(-MAX_HISTORY_MESSAGES),
      }),
    });

    if (response.status === 401) {
      state.csrfToken = "";
      window.location.replace("/admin/login");
      throw new Error("Your admin session has expired. Sign in again.");
    }
    if (!response.ok) {
      let payload;
      try { payload = await response.json(); } catch (_) { payload = null; }
      const apiMessage = payload && payload.error && typeof payload.error.message === "string"
        ? payload.error.message
        : "Beanff Buddy couldn’t answer just now. Please try again.";
      throw new Error(apiMessage);
    }
    return readAnswerStream(response, onDelta);
  }

  async function sendQuestion(rawQuestion, options = {}) {
    const question = rawQuestion.trim();
    if (!question || state.busy || !state.csrfToken) return;
    const model = selectedModel();
    if (!model) {
      modelStatus.textContent = MODEL_REQUIRED_MESSAGE;
      modelSelect.focus();
      return;
    }
    if (options.retryNode) {
      options.retryNode.remove();
    } else {
      appendUserMessage(question);
    }

    input.value = "";
    resizeInput();
    setBusy(true);
    const assistant = makeMessage("assistant", "");
    conversation.append(assistant.message);
    scrollConversation();
    try {
      const payload = await getAnswer(question, model, (text) => {
        assistant.bubble.textContent += text;
        scrollConversation();
      });
      assistant.bubble.textContent = payload.answer.trim();
      state.history.push(
        { role: "user", content: question },
        { role: "assistant", content: payload.answer.trim() },
      );
      state.history = state.history.slice(-MAX_HISTORY_MESSAGES);
    } catch (error) {
      assistant.message.remove();
      const message = error instanceof Error && error.message
        ? error.message
        : "Beanff Buddy couldn’t answer just now. Check your connection and try again.";
      appendErrorMessage(question, message);
    } finally {
      setBusy(false);
      input.focus();
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    sendQuestion(input.value);
  });
  input.addEventListener("input", resizeInput);
  modelSelect.addEventListener("change", () => {
    modelStatus.textContent = selectedModel()
      ? "Prices are in USD per million tokens; actual charges may vary."
      : MODEL_REQUIRED_MESSAGE;
    setBusy(false);
  });
  refreshModelsButton.addEventListener("click", () => state.csrfToken ? loadModels() : initializeSession());
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      if (!sendButton.disabled) form.requestSubmit();
    }
  });
  newChatButton.addEventListener("click", () => {
    if (state.busy) return;
    state.history = [];
    conversation.replaceChildren();
    conversation.hidden = true;
    welcomePanel.hidden = false;
    status.textContent = "";
    newChatButton.disabled = true;
    input.value = "";
    resizeInput();
    input.focus();
  });

  logoutButton.addEventListener("click", async () => {
    logoutButton.disabled = true;
    try {
      const response = await fetch("/api/v1/admin/logout", { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": state.csrfToken } });
      if (!response.ok && response.status !== 401) throw new Error("Could not sign out. Try again.");
      state.csrfToken = "";
      window.location.replace("/admin/login");
    } catch (error) {
      status.textContent = error.message || "Could not sign out. Check your connection and try again.";
      logoutButton.disabled = false;
    }
  });

  async function initializeSession() {
    state.csrfToken = "";
    setBusy(false);
    refreshModelsButton.disabled = true;
    modelStatus.textContent = "Checking your admin session…";
    try {
      const response = await fetch("/api/v1/admin/session", { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } });
      if (response.status === 401) { window.location.replace("/admin/login"); return; }
      if (!response.ok) throw new Error("Could not check your admin session.");
      const session = await response.json();
      if (!session.authenticated || !session.csrf_token) { window.location.replace("/admin/login"); return; }
      state.csrfToken = session.csrf_token;
      refreshModelsButton.textContent = "Refresh list";
      await loadModels();
    } catch (_) {
      modelStatus.textContent = "Could not check your admin session. Check your connection and retry.";
      refreshModelsButton.textContent = "Retry connection";
      refreshModelsButton.disabled = false;
    }
  }

  renderSuggestions();
  window.addEventListener("pageshow", (event) => { if (event.persisted) initializeSession(); });
  resizeInput();
  setBusy(false);
  initializeSession();
})();
