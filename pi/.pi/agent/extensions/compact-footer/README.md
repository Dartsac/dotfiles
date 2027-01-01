# Compact footer

Personal Pi footer. Run `/reload` to load changes. `/compact-footer` toggles the default footer.

Named sessions show `[session name]` before the model and directory. Unnamed sessions keep the existing layout; renames appear on the next render.

## On a phone

At 50 columns or fewer (a phone's SSH app in portrait is about 45; a desk pane is rarely this narrow) the footer is compact, so each piece fits instead of being cut off at the right edge:

```
5h 2% 24m · 7d 76% 2d 2h · ctx 12%
claude-opus-5-5 high                      ↺ 1
herdr-phone-screen-size  +2 ~3 -1 ↑1
```

No bars, no `reset` or `session … (est.)` wording, and no provider or folder. No session name either: Herdr's tab shows it (`pi:crystal-business`).

In a git folder a third line has the branch, which Herdr's phone layout doesn't show (a job's worktree is named for it), and what changed on it: `+` new files (untracked or added), `~` changed, `-` deleted, `!` conflicts, `↑`/`↓` commits ahead of and behind its upstream. A clean branch shows its name alone. The counts come from `git status`, run only while the footer is this narrow: every 5 seconds, so changes made outside Pi show while it is idle. A provider without quota data shows `cost $0.432` (or `budget 40% $2.000/$5`) before `ctx`.

## Data sources

- Uses the `pi-usage` extension's existing footer status. No new credentials or network requests.
- Selects data by the active provider, not by hardcoded model names.
- Recognizes Codex, Claude, Copilot, OpenCode Go/Zen, Kimi Coding, Z.AI/global/CN, Xiaomi token plans, and OpenRouter.
- Only displays data the installed usage extension actually supplies. Provider support does not guarantee numerical quota availability.
- Premium/request/rolling/weekly/monthly percentages retain their labels. OpenRouter spending/credit text is labelled `account`, not converted to a quota percentage.
- Codex/Claude two-window summaries retain the installed extension's usual 5h/7d convention. A lone available window is labelled `quota` because its identity is ambiguous. Nonstandard Codex window lengths cannot be recovered from the upstream footer text.
- Unknown providers (including Google Gemini and Vertex) show `quota: unavailable` and a provider-specific parent-session cost estimate when pricing and usage are available. This is NOT account-wide spend, a vendor invoice, or an aggregate of all child sessions. Free/unpriced models show cost unavailable rather than a misleading zero.

## Optional budget fallback

Select a provider with no quota data, then run `/footer-budget 5` for a USD 5 estimated session budget. `/footer-budget off` removes it. Positive finite amounts only.

Budget limits are stored by provider in `~/.pi/agent/compact-footer.json` (or Pi's configured agent directory). The limit persists, but usage comes from the current parent session, including entries before compaction. New sessions start their own totals. This is a display-only target, not an enforced spending cap. It is not a daily/monthly budget or account quota. Models of the same provider share this estimate.

## Limitations

The installed pi-usage extension has no public structured quota event, so this adapter parses its compact display status. A window in a changed format remains visible as raw text, while a changed provider label reads as no quota data; rounded reset durations remain approximate. It cannot obtain Gemini account quota from this data source. No fabricated account limits are used.

pi-rewind's checkpoint count is shown right-aligned on the second line with a ↺ icon (replacing its `◆`) instead of taking its own row; it is hidden if the terminal is too narrow to fit it. Other extensions' operational statuses remain visible below the two main lines. Narrow terminals truncate lines safely. The normal Pi footer can be restored with `/compact-footer` or by removing this extension directory.

Tests: `node ~/dotfiles/.tests/pi-extensions.mjs compact-footer` (`format.test.ts`, `budget.test.ts`, and `footer.test.ts` for the lines at desk and phone widths).
