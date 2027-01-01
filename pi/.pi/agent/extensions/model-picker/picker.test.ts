import assert from "node:assert/strict";
import test from "node:test";
import picker, { latestOfEachFamily, offered } from "./index.ts";
import { AgentSession, initTheme, ModelSelectorComponent } from "@earendil-works/pi-coding-agent";
import { matchesKey, visibleWidth } from "@earendil-works/pi-tui";

const model = (id: string, reasoning = true) => ({
  id, provider: "test", name: id, reasoning,
  thinkingLevelMap: { xhigh: null, max: null },
});

function harness(options: Record<string, any> = {}) {
  const models = options.models ?? [model("alpha"), model("beta")];
  const changes: any[] = [];
  const notices: string[] = [];
  const shortcuts = new Map();
  const commands = new Map();
  const events = new Map();
  let level = "high";
  let component: any;
  const theme = { fg: (_color: string, text: string) => text, bold: (text: string) => text };
  const pi: any = {
    getThinkingLevel: () => level,
    setThinkingLevel: (next: string) => { level = next; changes.push(["thinking", next]); },
    setModel: async (next: any) => { if (options.auth === false) return false; changes.push(["model", next.id]); return true; },
    registerShortcut: (key: string, entry: any) => shortcuts.set(key, entry.handler),
    registerCommand: (name: string, entry: any) => commands.set(name, entry.handler),
    on: (event: string, handler: any) => events.set(event, handler),
  };
  const keys: Record<string, string> = {
    "tui.select.confirm": "enter", "tui.select.cancel": "esc",
    "tui.select.up": "up", "tui.select.down": "down",
    "tui.select.pageUp": "pageUp", "tui.select.pageDown": "pageDown", "tui.input.tab": "tab",
  };
  const ctx: any = {
    mode: options.mode ?? "tui", isIdle: () => options.busy !== true,
    model: options.current ?? models[0], scopedModels: options.scoped ?? [],
    modelRegistry: { getAvailable: () => models },
    ui: {
      notify: (text: string) => notices.push(text),
      custom: (factory: any) => new Promise(resolve => {
        component = factory({ requestRender() {} }, theme, { matches: (data: string, action: string) => keys[action] === data }, resolve);
        component.focused = true;
        for (const width of [1, 20, 80, 160]) assert.ok(component.render(width).every((line: string) => visibleWidth(line) <= width));
        for (const key of options.keys ?? []) component.handleInput(key);
      }),
    },
  };
  picker(pi);
  return { changes, notices, shortcuts, commands, events, run: () => shortcuts.get("ctrl+shift+alt+m")(ctx), get component() { return component; } };
}

test("Command+M bridge and slash command are the only registered picker routes", () => {
  const h = harness();
  assert.deepEqual([...h.shortcuts.keys()], ["ctrl+shift+alt+m"]);
  assert.deepEqual([...h.commands.keys()], ["model-picker"]);
  assert.ok(matchesKey("\u001b[109;8u", "ctrl+shift+alt+m"));
  assert.equal(matchesKey("\u001bm", "ctrl+shift+alt+m"), false);
});

test("Command+M searches by model substring and applies only after both choices", async () => {
  const h = harness();
  const pending = h.run();
  h.component.handleInput("bet");
  assert.match(h.component.render(160).join("\n"), /test\/beta/);
  assert.doesNotMatch(h.component.render(160).join("\n"), /test\/alpha/);
  h.component.handleInput("enter");
  assert.deepEqual(h.changes, []);
  h.component.handleInput("up");
  h.component.handleInput("enter");
  await pending;
  assert.deepEqual(h.changes, [["model", "beta"], ["thinking", "medium"]]);
});

test("search matches provider and display name", async () => {
  const h = harness({ keys: ["test bet", "enter", "enter"] });
  await h.run();
  assert.equal(h.changes[0][1], "beta");
});

for (const keys of [["esc"], ["down", "enter", "esc"]]) {
  test(`cancel leaves model and thinking unchanged: ${keys}`, async () => {
    const h = harness({ keys });
    await h.run();
    assert.deepEqual(h.changes, []);
  });
}

test("Tab returns to model selection without applying", async () => {
  const h = harness({ keys: ["down", "enter", "tab", "up", "enter", "enter"] });
  await h.run();
  assert.deepEqual(h.changes, [["model", "alpha"], ["thinking", "high"]]);
});

for (const [name, key] of [["Tab", "\t"], ["Left", "\x1b[D"]]) {
  test(`${name}, which leaves the search as it is, leaves the selection too`, async () => {
    const h = harness({ keys: ["a", "down", key, "enter", "enter"] });
    await h.run();
    assert.equal(h.changes[0][1], "beta");
  });
}

test("non-reasoning models offer only off", async () => {
  const h = harness({ models: [model("plain", false)], keys: ["enter", "enter"] });
  await h.run();
  assert.deepEqual(h.changes, [["model", "plain"], ["thinking", "off"]]);
});

test("scope limits models and supplies the initial thinking level", async () => {
  const beta = model("beta");
  const h = harness({ scoped: [{ model: beta, thinkingLevel: "low" }], keys: ["enter", "enter"] });
  await h.run();
  assert.deepEqual(h.changes, [["model", "beta"], ["thinking", "low"]]);
});

const latest = (...ids: string[]) => latestOfEachFamily(ids.map(id => ({ provider: "test", id }))).map(({ id }) => id);

test("each family keeps only its newest version, compared as numbers", () => {
  assert.deepEqual(latest("claude-fable-5", "claude-fable-5-1", "claude-fable-5-2", "claude-opus-5-5"), ["claude-fable-5-2", "claude-opus-5-5"]);
  assert.deepEqual(latest("claude-fable-5-3", "claude-fable-5-2"), ["claude-fable-5-3"]);
  assert.deepEqual(latest("claude-fable-5-9", "claude-fable-5-10"), ["claude-fable-5-10"]);
  assert.deepEqual(latest("claude-fable-5-2", "claude-fable-6"), ["claude-fable-6"]);
  assert.deepEqual(latest("gpt-6-sol", "gpt-6.2-sol", "gpt-6-luna", "gpt-6.3-astra"), ["gpt-6.2-sol", "gpt-6-luna", "gpt-6.3-astra"]);
  assert.deepEqual(latest("gemini-3.8-flash", "gemini-3.5-flash-lite"), ["gemini-3.8-flash", "gemini-3.5-flash-lite"]);
});

test("dated snapshots, previews and latest aliases belong to the family they name", () => {
  assert.deepEqual(latest("claude-haiku-4-5-20251001", "claude-haiku-4-5"), ["claude-haiku-4-5"]);
  assert.deepEqual(latest("claude-haiku-4-5-20251001", "claude-haiku-5-5"), ["claude-haiku-5-5"]);
  assert.deepEqual(latest("gemini-2.5-pro", "gemini-3.1-pro-preview-customtools", "gemini-3.1-pro-preview", "gemini-pro-latest"), ["gemini-3.1-pro-preview"]);
});

test("models without a version, and sizes that look like one, stay", () => {
  const ids = ["gemini-helium", "gemma-4-26b-a4b-it", "gemma-4-31b-it", "gemini-flash-latest"];
  assert.deepEqual(latest(...ids), ids);
});

test("providers do not replace each other's models", () => {
  const models = [{ provider: "a", id: "x-1" }, { provider: "b", id: "x-2" }];
  assert.deepEqual(latestOfEachFamily(models), models);
});

test("the picker offers only the newest version, and a scope is shown as configured", async () => {
  const models = [model("fable-5-1"), model("fable-5-2")];
  for (const [scoped, older] of [[[], false], [models.map(model => ({ model })), true]] as const) {
    const h = harness({ models, scoped });
    const pending = h.run();
    const screen = h.component.render(160).join("\n");
    assert.match(screen, /fable-5-2/);
    assert.equal(screen.includes("fable-5-1"), older);
    h.component.handleInput("esc");
    await pending;
  }
});

const start = (h: any, mode = "tui") => h.events.get("session_start")({}, { mode, ui: { addAutocompleteProvider() {} } });
const fables = ["fable-5-1", "fable-5-2"].map(id => model(id));

test("sessions without a TUI cycle as Pi does", () => {
  const { cycleModel } = AgentSession.prototype;
  for (const mode of ["rpc", "print", "json"]) start(harness(), mode);
  assert.equal(AgentSession.prototype.cycleModel, cycleModel);
});

test("/model lists only the newest versions, also when a refresh brings one", async () => {
  start(harness());
  start(harness()); // a reload loads the extension again
  initTheme("dark");
  let catalog = fables;
  const runtime = { getAvailableSnapshot: () => catalog, getModel() {}, getError() {}, refresh: async () => {
    catalog = [...fables, model("fable-5-3")];
    return { aborted: false, errors: new Map() };
  } };
  const selector = new ModelSelectorComponent({ requestRender() {} } as any, fables[0] as any, runtime as any, [], () => {}, () => {});
  const listed = () => selector.render(120).join("\n").match(/fable-5-\d/g);
  assert.deepEqual([...new Set(listed())], ["fable-5-2"]);
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual([...new Set(listed())], ["fable-5-3"]);
  selector.dispose();
});

test("Ctrl+P cycles through the newest versions and leaves the scope as it was", async () => {
  start(harness());
  for (const [scope, expected] of [[[], ["fable-5-2", "opus-5"]], [[{ model: fables[0] }], ["fable-5-1"]]] as const) {
    let cycled: string[] = [];
    const session = Object.create(AgentSession.prototype, {
      _scopedModels: { value: scope, writable: true },
      _modelRuntime: { value: { getAvailableSnapshot: () => [...fables, model("opus-5")] } },
      _cycleScopedModel: { value: async function () { cycled = this._scopedModels.map((entry: any) => entry.model.id); } },
    });
    await session.cycleModel("forward");
    assert.deepEqual(cycled, expected);
    assert.deepEqual(session.scopedModels, scope);
  }
});

test("/model suggestions leave out older versions, and other completions pass", async () => {
  const h = harness();
  const suggestions = async (line: string, scopedModels: any[] = []) => {
    let factory: any;
    h.events.get("session_start")({}, {
      mode: "tui", scopedModels, modelRegistry: { getAvailable: () => fables },
      ui: { addAutocompleteProvider: (next: any) => { factory = next; } },
    });
    const items = [...fables.map(({ id }) => ({ value: `test/${id}`, label: id })), { value: "notes.md", label: "notes.md" }];
    const result = await factory({ getSuggestions: async () => ({ prefix: "", items }) }).getSuggestions([line], 0, line.length, {});
    return result?.items.map((item: any) => item.label) ?? null;
  };
  assert.deepEqual(await suggestions("/model fab"), ["fable-5-2", "notes.md"]);
  assert.deepEqual(await suggestions("  /model fab"), ["fable-5-2", "notes.md"]);
  assert.deepEqual(await suggestions("/other fab"), ["fable-5-1", "fable-5-2", "notes.md"]);
  assert.deepEqual(await suggestions("/model fab", [{ model: fables[0] }]), ["fable-5-1", "fable-5-2", "notes.md"]);
});

test("a full model ID typed after /model comes first in its suggestions, also an older one", async () => {
  const catalog = ["fable-5-2", "fable-5", "fable-5-1"].map(id => model(id));
  let factory: any;
  harness().events.get("session_start")({}, {
    mode: "tui", scopedModels: [], modelRegistry: { getAvailable: () => catalog },
    ui: { addAutocompleteProvider: (next: any) => { factory = next; } },
  });
  // Enter inserts the first suggestion, unless another one's value starts with what was typed.
  const suggestions = async (typed: string) => {
    const line = `/model ${typed}`;
    const items = catalog.filter(({ id }) => `test/${id}`.includes(typed.trim().toLowerCase())).map(({ id }) => ({ value: `test/${id}`, label: id }));
    const result = await factory({ getSuggestions: async () => ({ prefix: typed, items }) }).getSuggestions([line], 0, line.length, {});
    return result.items.map((item: any) => item.label);
  };
  for (const typed of ["fable-5", "test/fable-5", "Fable-5", "fable-5 "]) assert.deepEqual(await suggestions(typed), ["fable-5", "fable-5-2"], typed);
  assert.deepEqual(await suggestions("fable-5-1"), ["fable-5-1"]);
  assert.deepEqual(await suggestions("fable-5-2"), ["fable-5-2"]);
  assert.deepEqual(await suggestions("fable"), ["fable-5-2"]);
});

test("a hidden model stays hidden until its family has a newer version", () => {
  const google = (...ids: string[]) => offered(ids.map(id => ({ provider: "google", id }))).map(({ id }) => id);
  assert.deepEqual(google("gemini-3.7-flash", "gemini-3.8-flash", "gemini-4-argon", "gemini-4-carbon"), ["gemini-4-carbon"]);
  assert.deepEqual(google("gemini-3.8-flash", "gemini-5-flash"), ["gemini-5-flash"]);
  const elsewhere = [{ provider: "test", id: "gemini-3.8-flash" }];
  assert.deepEqual(offered(elsewhere), elsewhere);
});

test("the picker, /model, its suggestions and Ctrl+P all leave out hidden models", async () => {
  const catalog = ["gemini-4-argon", "gemini-4-carbon"].map(id => ({ ...model(id), provider: "google" }));
  const h = harness({ models: catalog });
  let factory: any;
  h.events.get("session_start")({}, {
    mode: "tui", scopedModels: [], modelRegistry: { getAvailable: () => catalog },
    ui: { addAutocompleteProvider: (next: any) => { factory = next; } },
  });
  const pending = h.run();
  assert.doesNotMatch(h.component.render(160).join("\n"), /argon/);
  h.component.handleInput("esc");
  await pending;

  initTheme("dark");
  const runtime = { getAvailableSnapshot: () => catalog, getModel() {}, getError() {}, refresh: async () => ({ aborted: false, errors: new Map() }) };
  const selector = new ModelSelectorComponent({ requestRender() {} } as any, catalog[1] as any, runtime as any, [], () => {}, () => {});
  assert.doesNotMatch(selector.render(120).join("\n"), /argon/);
  selector.dispose();

  const items = catalog.map(({ id }) => ({ value: `google/${id}`, label: id }));
  const result = await factory({ getSuggestions: async () => ({ prefix: "", items }) }).getSuggestions(["/model gem"], 0, 10, {});
  assert.deepEqual(result.items.map((item: any) => item.label), ["gemini-4-carbon"]);
  // Typed in full, a hidden one is suggested, as an older one is.
  const full = "/model google/gemini-4-argon";
  const named = await factory({ getSuggestions: async () => ({ prefix: "", items }) }).getSuggestions([full], 0, full.length, {});
  assert.equal(named.items[0].label, "gemini-4-argon");

  let cycled: string[] = [];
  const session = Object.create(AgentSession.prototype, {
    _scopedModels: { value: [], writable: true },
    _modelRuntime: { value: runtime },
    _cycleScopedModel: { value: async function () { cycled = this._scopedModels.map((entry: any) => entry.model.id); } },
  });
  await session.cycleModel("forward");
  assert.deepEqual(cycled, ["gemini-4-carbon"]);

  // Pi takes an empty scope for none at all, and would cycle through every model.
  const onlyHidden = Object.create(AgentSession.prototype, {
    _scopedModels: { value: [], writable: true },
    _modelRuntime: { value: { getAvailableSnapshot: () => [catalog[0]] } },
    _cycleAvailableModel: { value: async () => assert.fail("cycled through hidden models") },
  });
  assert.equal(await onlyHidden.cycleModel("forward"), undefined);
});

test("unsupported thinking levels are omitted", async () => {
  const h = harness();
  const pending = h.run();
  h.component.handleInput("enter");
  assert.doesNotMatch(h.component.render(160).join("\n"), /xhigh|maximum/i);
  h.component.handleInput("esc");
  await pending;
});

test("no matches cannot apply anything", async () => {
  const h = harness({ keys: ["not-a-model", "enter", "esc"] });
  await h.run();
  assert.deepEqual(h.changes, []);
});

test("unavailable scoped models do not leak outside the scope", async () => {
  const h = harness({ scoped: [{ model: model("missing") }] });
  await h.run();
  assert.equal(h.component, undefined);
  assert.match(h.notices[0], /No authenticated models/);
});

test("authentication failure does not change thinking", async () => {
  const h = harness({ auth: false, keys: ["enter", "enter"] });
  await h.run();
  assert.deepEqual(h.changes, []);
  assert.match(h.notices[0], /authentication/);
});

test("busy and non-TUI sessions never open a picker", async () => {
  for (const options of [{ busy: true }, { mode: "rpc" }, { mode: "print" }, { models: [] }]) {
    const h = harness(options);
    await h.run();
    assert.equal(h.component, undefined);
  }
});

test("an active picker cannot be opened again", async () => {
  const h = harness();
  const pending = h.run();
  const original = h.component;
  await h.run();
  assert.equal(h.component, original);
  h.component.handleInput("esc");
  await pending;
});

test("work starting while picker is open prevents stale application", async () => {
  const options = { busy: false };
  const h = harness(options);
  const pending = h.run();
  options.busy = true;
  h.component.handleInput("enter");
  h.component.handleInput("enter");
  await pending;
  assert.deepEqual(h.changes, []);
  assert.match(h.notices[0], /response started/);
});
