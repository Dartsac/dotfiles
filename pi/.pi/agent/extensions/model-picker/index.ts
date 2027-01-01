import { clampThinkingLevel, getSupportedThinkingLevels } from "@earendil-works/pi-ai";
import { AgentSession, type ExtensionAPI, type ExtensionContext, ModelSelectorComponent } from "@earendil-works/pi-coding-agent";
import { Input, SelectList, truncateToWidth } from "@earendil-works/pi-tui";

type Level = ReturnType<ExtensionAPI["getThinkingLevel"]>;

const modelKey = (model: { provider: string; id: string }) => `${model.provider}/${model.id}`;

/** "claude-fable-5-2" is version 5.2 of "claude-fable". Snapshot dates, "-preview…" and "-latest" are neither. */
function parseId(id: string) {
  const base = id.replace(/-(\d{8}|\d{4}-\d{2}-\d{2})$/, "").replace(/-(latest|preview.*)$/, "");
  // Whole one- or two-digit parts only, so the size in "gemma-4-26b" stays in the family name.
  const version = /-(\d{1,2}(?:[.-]\d{1,2})*)(?=-|$)/.exec(base);
  return {
    family: version ? base.replace(version[0], "") : base,
    version: version ? version[1].split(/[.-]/).map(Number) : [],
  };
}

/** The newest version of each model family of each provider, in the order given. */
export function latestOfEachFamily<T extends { provider: string; id: string }>(models: readonly T[]): T[] {
  const newest = new Map<string, { model: T; version: number[] }>();
  for (const model of models) {
    const { family, version } = parseId(model.id);
    const key = modelKey({ provider: model.provider, id: family });
    const best = newest.get(key);
    if (best) {
      const length = Math.max(version.length, best.version.length);
      const difference = Array.from({ length }, (_, i) => (version[i] ?? 0) - (best.version[i] ?? 0)).find(Boolean) ?? 0;
      // Same version: the shorter ID is the plain one, without a date or a variant.
      if (difference < 0 || (difference === 0 && model.id.length >= best.model.id.length)) continue;
    }
    newest.set(key, { model, version });
  }
  const kept = new Set([...newest.values()].map(({ model }) => model));
  return models.filter(model => kept.has(model));
}

/** Newest versions the owner has no use for. A newer version of one is offered again, to be judged anew. */
const HIDDEN = new Set([
  "google/gemini-3.1-pro-preview",
  "google/gemini-3.5-flash-lite",
  "google/gemini-3.8-flash",
  "google/gemini-4-argon", // deprecated: Google routes it to Carbon
  "google/gemini-4-hydrogen",
  "google/gemini-robotics-er-2-preview",
  "google/gemma-4-26b-a4b-it",
  "google/gemma-4-31b-it",
]);

/** The models to choose from: the newest of each family, without the hidden ones. */
export const offered = <T extends { provider: string; id: string }>(models: readonly T[]): T[] =>
  latestOfEachFamily(models).filter(model => !HIDDEN.has(modelKey(model)));

// Pi has no setting for "newest only", and its catalog must keep the older models: subagents and settings
// name them. So only what Pi shows is filtered. The patches outlive /reload, are installed once and
// read the filter from here, where each load of this file puts its own.
const shared: { offered: typeof offered; patched?: boolean } =
  ((globalThis as any)[Symbol.for("pi-model-picker.shared")] ??= {});
shared.offered = offered;

function installPatches() {
  if (shared.patched) return;
  shared.patched = true;

  // Every list of all models that /model shows goes through sortModels, also after a catalog refresh.
  const selector = ModelSelectorComponent.prototype as any;
  const sortModels = selector.sortModels;
  if (sortModels) {
    selector.sortModels = function (items: { provider: string; id: string }[]) {
      return sortModels.call(this, shared.offered(items));
    };
  }

  // Ctrl+P: without a scope, cycle as if the newest versions were it. Pi reads the scope before its first await.
  const cycleModel = AgentSession.prototype.cycleModel;
  AgentSession.prototype.cycleModel = function (...args) {
    if (this.scopedModels.length) return cycleModel.apply(this, args);
    const models = shared.offered(this.modelRuntime.getAvailableSnapshot());
    if (!models.length) return Promise.resolve(undefined); // Pi takes an empty scope for none at all
    this.setScopedModels(models.map(model => ({ model })));
    try {
      return cycleModel.apply(this, args);
    } finally {
      this.setScopedModels([]);
    }
  };
}

/**
 * Leaves models that are not offered out of the suggestions for "/model …". One typed in full stays and
 * comes first: Enter inserts the first suggestion, else a newer version whose ID starts with the typed one.
 */
function filterModelSuggestions(ctx: ExtensionContext) {
  ctx.ui.addAutocompleteProvider(current => ({
    triggerCharacters: current.triggerCharacters,
    async getSuggestions(lines, line, col, options) {
      const suggestions = await current.getSuggestions(lines, line, col, options);
      const typed = /^\s*\/model\s(.*)$/.exec((lines[line] ?? "").slice(0, col))?.[1].trim().toLowerCase();
      if (!suggestions || ctx.scopedModels.length || typed === undefined) return suggestions;
      const available = ctx.modelRegistry.getAvailable();
      const leftOut = new Set(available.map(modelKey));
      for (const model of offered(available)) leftOut.delete(modelKey(model));
      const named = new Set(available.filter(model => [model.id, modelKey(model)].some(id => id.toLowerCase() === typed)).map(modelKey));
      const items = [
        ...suggestions.items.filter(item => named.has(item.value)),
        ...suggestions.items.filter(item => !named.has(item.value) && !leftOut.has(item.value)),
      ];
      return items.length ? { ...suggestions, items } : null;
    },
    applyCompletion: (...args) => current.applyCompletion(...args),
    shouldTriggerFileCompletion: (...args) => current.shouldTriggerFileCompletion?.(...args) ?? true,
  }));
}

const MODEL_ROWS = 9;
const DESCRIPTION = "Pick model and thinking level (Command+M in Ghostty)";

const descriptions: Record<Level, string> = {
  off: "No thinking budget",
  minimal: "Smallest thinking budget",
  low: "Lower thinking budget",
  medium: "Balanced thinking budget",
  high: "Higher thinking budget",
  xhigh: "Extra-high thinking budget",
  max: "Maximum thinking budget",
};

export default function modelPicker(pi: ExtensionAPI) {
  let open = false;
  pi.on("session_start", (_event, ctx) => {
    if (ctx.mode !== "tui") return;
    installPatches();
    filterModelSuggestions(ctx);
  });

  async function show(ctx: ExtensionContext) {
    if (ctx.mode !== "tui" || open) return;
    if (!ctx.isIdle()) {
      ctx.ui.notify("Wait for the current response to finish before changing model and thinking.", "info");
      return;
    }
    open = true;
    try {
      const available = ctx.modelRegistry.getAvailable();
      const availableKeys = new Set(available.map(modelKey));
      const scoped = ctx.scopedModels ?? [];
      const models = scoped.length
        ? scoped.filter(({ model }) => availableKeys.has(modelKey(model)))
        : offered(available).map(model => ({ model, thinkingLevel: undefined }));
      if (!models.length) {
        ctx.ui.notify("No authenticated models available in the current scope. Check /login and /scoped-models.", "warning");
        return;
      }
      const current = ctx.model && modelKey(ctx.model);
      const initialLevel = pi.getThinkingLevel();
      const result = await ctx.ui.custom<{ index: number; level: Level } | undefined>((tui, theme, kb, done) => {
        const input = new Input({ prompt: "Search: ", placeholder: "model name or provider" });
        const listTheme = {
          selectedPrefix: (text: string) => theme.fg("accent", text),
          selectedText: (text: string) => theme.fg("accent", text),
          description: (text: string) => theme.fg("muted", text),
          scrollInfo: (text: string) => theme.fg("dim", text),
          noMatch: (text: string) => theme.fg("warning", text),
        };
        const keys = models.map(({ model }) => modelKey(model));
        const items = models.map(({ model }, index) => ({
          value: String(index),
          label: keys[index] === current ? `${keys[index]} (current)` : keys[index],
          description: model.name,
        }));
        // Lowercased once so each keystroke only does substring checks.
        const haystacks = items.map(item => `${item.label} ${item.description}`.toLowerCase());
        let visibleItems = items;
        let modelList = new SelectList(visibleItems, MODEL_ROWS, listTheme);
        modelList.setSelectedIndex(Math.max(0, keys.indexOf(current ?? "")));
        let stage: "model" | "thinking" = "model";
        let selectedIndex = 0;
        let thinkingList: SelectList;
        let thinkingItems: typeof items = [];
        function selectModel(value: string) {
          selectedIndex = Number(value);
          const { model, thinkingLevel } = models[selectedIndex];
          const levels = getSupportedThinkingLevels(model);
          if (!levels.length) return;
          const suggested = clampThinkingLevel(model, thinkingLevel ?? initialLevel);
          thinkingItems = levels.map(level => ({
            value: level,
            label: level,
            description: descriptions[level] + (level === suggested ? " (selected)" : ""),
          }));
          thinkingList = new SelectList(thinkingItems, 7, listTheme);
          thinkingList.setSelectedIndex(Math.max(0, levels.indexOf(suggested)));
          stage = "thinking";
        }
        const component = {
          capturesViewportInput: true,
          get focused() { return input.focused; },
          set focused(value: boolean) { input.focused = value; },
          render(width: number) {
            const lines = stage === "model" ? [
              theme.fg("accent", theme.bold("Model + thinking · 1/2 Choose model")),
              ...input.render(width),
              ...modelList.render(width),
              theme.fg("dim", "Type to search · ↑↓ move · Enter next · Esc cancel"),
            ] : [
              theme.fg("accent", theme.bold("Model + thinking · 2/2 Choose thinking level")),
              theme.fg("muted", items[selectedIndex].label),
              ...thinkingList.render(width),
              theme.fg("dim", "↑↓ move · Enter apply · Esc cancel · Tab back to models"),
            ];
            return lines.map(line => truncateToWidth(line, width));
          },
          invalidate() { input.invalidate(); modelList.invalidate(); thinkingList?.invalidate(); },
          handleInput(data: string) {
            if (kb.matches(data, "tui.select.cancel")) { done(undefined); return; }
            if (stage === "thinking" && kb.matches(data, "tui.input.tab")) {
              stage = "model";
            } else {
              const list = stage === "model" ? modelList : thinkingList;
              const choices = stage === "model" ? visibleItems : thinkingItems;
              // Resolve selection keys with Pi's injected manager, not a module-global copy.
              const selected = list.getSelectedItem();
              const index = choices.findIndex(item => item.value === selected?.value);
              const up = kb.matches(data, "tui.select.up");
              const down = kb.matches(data, "tui.select.down");
              const pageUp = kb.matches(data, "tui.select.pageUp");
              const pageDown = kb.matches(data, "tui.select.pageDown");
              if (kb.matches(data, "tui.select.confirm")) {
                if (selected) {
                  if (stage === "model") selectModel(selected.value);
                  else done({ index: selectedIndex, level: selected.value as Level });
                }
              } else if (choices.length && (up || down || pageUp || pageDown)) {
                const next = up ? (index - 1 + choices.length) % choices.length
                  : down ? (index + 1) % choices.length
                  : Math.max(0, Math.min(choices.length - 1, index + (pageUp ? -MODEL_ROWS : MODEL_ROWS)));
                list.setSelectedIndex(next);
              } else if (stage === "model") {
                const search = input.getValue();
                input.handleInput(data);
                // The same search keeps its list, and the model selected in it.
                if (input.getValue() !== search) {
                  const terms = input.getValue().toLowerCase().split(/\s+/).filter(Boolean);
                  visibleItems = items.filter((_, i) => terms.every(term => haystacks[i].includes(term)));
                  modelList = new SelectList(visibleItems, MODEL_ROWS, listTheme);
                }
              }
            }
            tui.requestRender();
          },
        };
        return component;
      }, { blocked: { kind: "question", message: "Choose model and thinking level" } });
      if (!result) return;
      // Do not apply a stale selection if work started while the picker was visible.
      if (!ctx.isIdle()) {
        ctx.ui.notify("Model selection cancelled because a response started. Reopen with Command+M when idle.", "warning");
        return;
      }
      const { model } = models[result.index];
      if (!await pi.setModel(model)) {
        ctx.ui.notify(`Cannot select ${modelKey(model)}: authentication is unavailable.`, "error");
        return;
      }
      pi.setThinkingLevel(result.level);
      ctx.ui.notify(`${modelKey(model)} · thinking: ${pi.getThinkingLevel()}`, "info");
    } catch (error) {
      ctx.ui.notify(`Model picker failed: ${error instanceof Error ? error.message : String(error)}`, "error");
    } finally {
      open = false;
    }
  }

  // Ghostty sends this unused chord for Command+M; tmux drops native Super modifiers.
  // Do not bind Alt+M: Option+M must no longer open the picker.
  pi.registerShortcut("ctrl+shift+alt+m", { description: DESCRIPTION, handler: show });
  pi.registerCommand("model-picker", {
    description: DESCRIPTION,
    handler: async (_args, ctx) => show(ctx),
  });
}
