// Browser-independent checks of the editor state and API requests.
// Run with: node --test tests/test_knowledge_ui.js
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../app/ui/knowledge.js"), "utf8");
const markup = fs.readFileSync(path.join(__dirname, "../app/ui/knowledge.html"), "utf8");

async function harness(options = {}) {
  const nodes = new Map();
  const all = [];
  let document;
  class Node {
    constructor(tag = "div") { this.tagName = tag; this.value = ""; this.hidden = false; this.disabled = false; this.checked = false; this.children = []; this.dataset = {}; this.listeners = {}; this.textContent = ""; all.push(this); }
    append(child) { this.children.push(child); }
    replaceChildren(...children) { this.children = children; }
    setAttribute(name, value) { this[name] = value; }
    addEventListener(name, callback) { this.listeners[name] = callback; }
    querySelector() { return this.fieldset ||= new Node("fieldset"); }
    contains(node) { return this.children.includes(node); }
    focus() { document.activeElement = this; }
    reportValidity() { return true; }
    reset() {}
    fire(name) { this.listeners[name]?.({ preventDefault() {} }); }
  }
  for (const match of markup.matchAll(/<([a-z][a-z0-9]*)\b[^>]*\bid="([^"]+)"[^>]*>/g)) nodes.set(match[2], new Node(match[1]));
  document = {
    activeElement: null, hidden: false,
    getElementById: (id) => { assert.ok(nodes.has(id), `Element ${id} exists`); return nodes.get(id); },
    createElement: (tag) => new Node(tag),
    querySelectorAll: (selector) => selector === "button" ? all.filter((node) => node.tagName === "button") : all.filter((node) => node.tagName === "fieldset"),
  };
  let source = { id: "source-1", title: "Brew notes", kind: "text", enabled: true, revision: 1, units: [{ id: "unit-1", key: "first", kind: "code", content: "const dose = 18;", result: { content: "Use 18 grams.", topics: ["brewing"], status: "approved" } }], job: { status: "completed" }, ...options.source };
  const calls = [];
  let conflict = false;
  let config = { text_model: "", video_model: "", languages: ["en"], ...options.config };
  let catalog = options.catalog || { text_models: [{ id: "test/text", name: "Text" }, { id: "test/video", name: "Video" }], video_models: [{ id: "test/video", name: "Video" }] };
  let catalogError = options.catalogError || false;
  const fetch = async (url, options) => {
    calls.push({ url, ...options });
    let body;
    let status = 200;
    if (url.endsWith("/session")) body = { authenticated: true, csrf_token: "csrf-fixture" };
    else if (url.endsWith("/knowledge/config")) { if (options.method === "PUT") config = JSON.parse(options.body); body = config; }
    else if (url.endsWith("/knowledge/models")) { body = catalogError ? { error: { message: "Catalog unavailable. Please retry." } } : catalog; status = catalogError ? 503 : 200; }
    else if (url.endsWith("/knowledge/vpn") || /\/knowledge\/vpn\/(connect|disconnect|profile)$/.test(url)) body = { configured: true, status: "disconnected", profile_name: "private.ovpn", credentials_set: true };
    else if (url.endsWith("/knowledge/connection")) body = { ok: true, model_count: 2 };
    else if (url.endsWith("/knowledge/sources")) body = { data: [{ ...source, unit_count: source.units.length }], worker: {}, rebuild: {} };
    else if (options.method === "PUT" && url.includes("/labels/")) {
      if (conflict) { status = 409; body = { detail: "Source changed" }; }
      else { const saved = JSON.parse(options.body); source.units[0].label = saved; source.revision += 1; body = source; }
    } else if (url.endsWith("/sources/source-1")) body = source;
    else throw new Error(`Unexpected endpoint: ${url}`);
    return { ok: status < 400, status, json: async () => structuredClone(body) };
  };
  const window = { confirm: () => true, addEventListener() {}, location: { replace() {} } };
  const timers = new Map();
  let timerId = 0;
  const context = vm.createContext({ document, window, fetch, FormData, AbortController, setTimeout: (callback, delay) => { timers.set(++timerId, { callback, delay }); return timerId; }, clearTimeout: (id) => timers.delete(id) });
  vm.runInContext(script, context);
  const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(setImmediate); };
  await settle();
  nodes.get("source-list").children[0].fire("click");
  await settle();
  assert.notEqual(nodes.get("page-message").className, "notice notice--error", nodes.get("page-message").textContent);
  return { nodes, calls, settle, updateCatalog: (value, error = false) => { catalog = value; catalogError = error; }, poll: async () => { await [...timers.values()].find((timer) => timer.delay === 5000).callback(); await settle(); }, setConflict: (value) => { conflict = value; }, updateSource: (update) => { source = update(source); } };
}

test("opening a unit preserves original code until a suggestion is explicitly accepted", async () => {
  const { nodes } = await harness();
  assert.match(nodes.get("suggestion-summary").textContent, /Automatically approved.*brewing/i);
  assert.match(nodes.get("suggestion-help").textContent, /already available to the assistant/i);
  assert.equal(nodes.get("review-content").value, "const dose = 18;");
  assert.equal(nodes.get("review-status").value, "pending");
  assert.equal(nodes.get("topic-brewing").checked, false);
  nodes.get("accept-suggestion").fire("click");
  assert.equal(nodes.get("review-content").value, "Use 18 grams.");
  assert.equal(nodes.get("topic-brewing").checked, true);
  assert.equal(nodes.get("review-status").value, "pending");
});

test("uncertain processing stays visibly pending for admin review", async () => {
  const { nodes } = await harness({ source: { units: [{ id: "unit-1", key: "first", kind: "text", content: "Uncertain coffee note.",
    result: { content: "Uncertain coffee note.", topics: ["tweaking"], status: "pending", reason: "Claim is uncertain." } }] } });
  assert.match(nodes.get("suggestion-summary").textContent, /Needs admin review/i);
  assert.match(nodes.get("suggestion-reason").textContent, /tweaking.*pending/i);
  assert.match(nodes.get("suggestion-help").textContent, /not used in answers/i);
});

test("review saves include the current revision, CSRF token, and manually chosen status", async () => {
  const { nodes, calls, settle } = await harness();
  nodes.get("review-content").value = "const dose = 20;";
  nodes.get("review-status").value = "approved";
  nodes.get("topic-tweaking").checked = true;
  nodes.get("review-form").fire("input");
  nodes.get("review-form").fire("submit");
  await settle();
  const write = calls.find((call) => call.method === "PUT");
  assert.equal(write.headers["X-CSRF-Token"], "csrf-fixture");
  assert.equal(write.credentials, "same-origin");
  assert.deepEqual(JSON.parse(write.body), { revision: 1, content: "const dose = 20;", topics: ["tweaking"], status: "approved", note: "" });
  assert.equal(nodes.get("review-content").value, "const dose = 20;");
  assert.equal(nodes.get("review-dirty").textContent, "Only approved notes are used in answers.");
  assert.match(nodes.get("suggestion-summary").textContent, /Admin review takes precedence/i);
});

test("a revision conflict keeps the draft and only adopts latest revision on explicit reload", async () => {
  const { nodes, calls, settle, setConflict, updateSource } = await harness();
  nodes.get("review-content").value = "My unsaved correction";
  nodes.get("review-form").fire("input");
  setConflict(true);
  nodes.get("review-form").fire("submit");
  await settle();
  assert.equal(nodes.get("conflict").hidden, false);
  assert.equal(nodes.get("review-content").value, "My unsaved correction");
  updateSource((source) => ({ ...source, revision: 2, units: [{ ...source.units[0], content: "Latest extracted text", label: { content: "Another review", status: "approved", topics: ["brewing"] } }] }));
  nodes.get("conflict-keep").fire("click");
  await settle();
  assert.equal(nodes.get("review-content").value, "My unsaved correction");
  assert.equal(nodes.get("original-content").textContent, "Latest extracted text");
  assert.equal(nodes.get("saved-review-content").textContent, "Another review");
  assert.equal(nodes.get("conflict").hidden, true);
  setConflict(false);
  nodes.get("review-form").fire("submit");
  await settle();
  const writes = calls.filter((call) => call.method === "PUT");
  assert.equal(JSON.parse(writes.at(-1).body).revision, 2);
});

test("list polling reports changes without refreshing dirty source details or review", async () => {
  const { nodes, calls, poll, updateSource } = await harness();
  nodes.get("edit-title").value = "Draft title";
  nodes.get("source-form").fire("input");
  nodes.get("review-content").value = "Draft review";
  nodes.get("review-form").fire("input");
  updateSource((source) => ({ ...source, revision: 5, title: "New server title", units: [{ ...source.units[0], content: "New original" }] }));
  const detailRequests = calls.filter((call) => call.url.endsWith("/sources/source-1")).length;
  await poll();
  assert.equal(nodes.get("edit-title").value, "Draft title");
  assert.equal(nodes.get("review-content").value, "Draft review");
  assert.equal(nodes.get("source-update").hidden, false);
  assert.equal(calls.filter((call) => call.url.endsWith("/sources/source-1")).length, detailRequests);
});

test("processing catalog offers separate text and video choices without choosing a default", async () => {
  const { nodes } = await harness();
  assert.equal(nodes.get("text-model").tagName, "select");
  assert.equal(nodes.get("video-model").tagName, "select");
  assert.deepEqual(nodes.get("text-model").children.map((option) => option.value), ["", "test/text", "test/video"]);
  assert.deepEqual(nodes.get("video-model").children.map((option) => option.value), ["", "test/video"]);
  assert.equal(nodes.get("text-model").value, "");
  assert.equal(nodes.get("video-model").value, "");
});

test("saved models absent from the catalog stay selected and visibly unavailable", async () => {
  const { nodes } = await harness({ config: { text_model: "old/text", video_model: "old/video" } });
  for (const [id, model] of [["text-model", "old/text"], ["video-model", "old/video"]]) {
    assert.equal(nodes.get(id).value, model);
    assert.match(nodes.get(id).children.find((option) => option.value === model)?.textContent || "", /unavailable/i);
  }
});

test("both processing selectors show input and output USD prices per million tokens", async () => {
  const models = [
    { id: "test/paid", name: "Paid", pricing: { prompt: "0.00000015", completion: "0.0000006" } },
    { id: "test/free", name: "Free", pricing: { prompt: "0", completion: 0 } },
    { id: "test/unknown", name: "Unknown", pricing: { prompt: null, completion: "NaN" } },
    { id: "test/tiny", name: "Tiny", pricing: { prompt: "0.0000000000001", completion: "1e-9999" } },
  ];
  const { nodes } = await harness({ catalog: { text_models: models, video_models: models } });
  for (const kind of ["text", "video"]) {
    const labels = nodes.get(`${kind}-model`).children.map((option) => option.textContent);
    assert.match(labels[1], /Input \$0\.15 \/ output \$0\.60 per 1M tokens/);
    assert.match(labels[2], /Input \$0\.00 \/ output \$0\.00 per 1M tokens/);
    assert.match(labels[3], /Input unavailable \/ output unavailable per 1M tokens/);
    assert.match(labels[4], /Input <\$0\.000001 \/ output unavailable per 1M tokens/);
  }
});

test("refreshing a changed catalog retains unsaved selections and language edits", async () => {
  const { nodes, updateCatalog, settle, calls } = await harness();
  nodes.get("text-model").value = "test/text";
  nodes.get("video-model").value = "test/video";
  nodes.get("languages").value = "zh-Hant, en";
  nodes.get("config-form").fire("input");
  updateCatalog({ text_models: [], video_models: [] });
  nodes.get("refresh-processing-models").fire("click");
  await settle();
  assert.equal(nodes.get("text-model").value, "test/text");
  assert.equal(nodes.get("video-model").value, "test/video");
  assert.equal(nodes.get("languages").value, "zh-Hant, en");
  nodes.get("config-form").fire("submit");
  await settle();
  const write = calls.find((call) => call.method === "PUT" && call.url.endsWith("/config"));
  assert.deepEqual(JSON.parse(write.body), { text_model: "test/text", video_model: "test/video", languages: ["zh-Hant", "en"], provider: "openrouter", base_url: "", response_format: "json_schema", max_output_tokens: 8000, vpn_enabled: false, clear_api_key: false });
});

test("catalog failure leaves saved values and existing choices intact with a retry control", async () => {
  const { nodes, updateCatalog, settle } = await harness({ config: { text_model: "test/text", video_model: "test/video" } });
  const previous = nodes.get("text-model").children.map((option) => option.value);
  updateCatalog(null, true);
  nodes.get("refresh-processing-models").fire("click");
  await settle();
  assert.equal(nodes.get("text-model").value, "test/text");
  assert.equal(nodes.get("video-model").value, "test/video");
  assert.deepEqual(nodes.get("text-model").children.map((option) => option.value), previous);
  assert.match(nodes.get("processing-model-status").textContent, /retry|refresh/i);
  assert.equal(nodes.get("refresh-processing-models").disabled, false);
});

test("first catalog failure still exposes saved unavailable choices and blank fallback choices", async () => {
  const { nodes } = await harness({ config: { text_model: "old/text" }, catalogError: true });
  assert.equal(nodes.get("text-model").value, "old/text");
  assert.deepEqual(nodes.get("text-model").children.map((option) => option.value), ["", "old/text"]);
  assert.deepEqual(nodes.get("video-model").children.map((option) => option.value), [""]);
});

test("discovered sources show the original source-relative path as text", async () => {
  const { nodes } = await harness({ source: { origin_path: 'seed/数据集说明.md' } });
  assert.match(nodes.get("source-summary").textContent, /seed\/数据集说明\.md/);
});

test("custom API saves manual model and write-only key, then clears the password field", async () => {
  const { nodes, calls, settle } = await harness();
  nodes.get("processing-provider").value = "openai_compatible";
  nodes.get("processing-provider").fire("change");
  assert.equal(nodes.get("custom-provider-fields").hidden, false);
  nodes.get("processing-base-url").value = "http://10.0.0.5:8000/v1";
  nodes.get("processing-api-key").value = "fixture-private-key";
  nodes.get("manual-text-model").value = "local-qwen";
  nodes.get("processing-response-format").value = "json_object";
  nodes.get("processing-vpn-enabled").checked = true;
  nodes.get("config-form").fire("submit");
  await settle();
  const saved = JSON.parse(calls.find((call) => call.method === "PUT" && call.url.endsWith("/config")).body);
  assert.equal(saved.text_model, "local-qwen");
  assert.equal(saved.base_url, "http://10.0.0.5:8000/v1");
  assert.equal(saved.api_key, "fixture-private-key");
  assert.equal(saved.vpn_enabled, true);
  assert.equal(nodes.get("processing-api-key").value, "");
  assert.equal(nodes.get("text-model").value, "local-qwen");
});

test("blank API key is omitted and explicit removal is sent", async () => {
  const { nodes, calls, settle } = await harness({ config: { provider: "openai_compatible", base_url: "http://10.0.0.5/v1", api_key_set: true } });
  assert.match(nodes.get("processing-key-status").textContent, /key is saved/i);
  nodes.get("processing-clear-key").checked = true;
  nodes.get("config-form").fire("submit");
  await settle();
  const saved = JSON.parse(calls.find((call) => call.method === "PUT").body);
  assert.equal("api_key" in saved, false);
  assert.equal(saved.clear_api_key, true);
});

test("VPN connection actions send CSRF and render status without secrets", async () => {
  const { nodes, calls, settle } = await harness();
  nodes.get("vpn-connect").fire("click");
  await settle();
  const request = calls.find((call) => call.url.endsWith("/vpn/connect"));
  assert.equal(request.method, "POST");
  assert.equal(request.headers["X-CSRF-Token"], "csrf-fixture");
  assert.match(nodes.get("vpn-status").textContent, /private.ovpn/);
  nodes.get("vpn-disconnect").fire("click");
  await settle();
  assert.ok(calls.find((call) => call.url.endsWith("/vpn/disconnect")));
});

test("connection test requires saved preferences and never sends a generation request", async () => {
  const { nodes, calls, settle } = await harness();
  nodes.get("test-processing-connection").fire("click");
  await settle();
  assert.match(nodes.get("processing-connection-status").textContent, /successful/);
  const count = calls.filter((call) => call.url.endsWith("/connection")).length;
  nodes.get("config-form").fire("input");
  nodes.get("test-processing-connection").fire("click");
  await settle();
  assert.equal(calls.filter((call) => call.url.endsWith("/connection")).length, count);
  assert.match(nodes.get("page-message").textContent, /Save processing preferences/);
});
