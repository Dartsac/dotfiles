// Dotfiles-owned replacement for Herdr's Pi lifecycle reporter. The managed
// integration remains installed but is excluded in Pi settings: one authority
// for state, with pi-subagents retaining ownership of its summary metadata.
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { Supervision, asyncRunsRoot, clean, hasChildIssue, nestedEventsRoot, nestedRunsRoot, pendingRequests, supervisorRoot } from "./supervision.mjs";
import { ChildTabs, ForegroundRuns, isLive, nestedFromEvents, readChild, scanChildren, treeTokens, viewerSessionRoots } from "./children.mjs";
import { request } from "./rpc.mjs";
import { TOPIC_ATTEMPTS, generateTopic, jobTopic, messageText } from "./topic.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const agentDir = () => process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), ".pi/agent");
// Session entry recording whether this task's children had failures, so a
// /reload doesn't forget a failure that pi-subagents already delivered.
const ISSUES_ENTRY = "dotfiles-herdr-child-issues";
// Session entry recording when a finished job cleared rows from the tree, so a
// /reload while the next job goes on doesn't bring back earlier jobs' failures.
const JOB_ENTRY = "dotfiles-herdr-job-finished";
// Session entry holding a foreground run of the parent's that ended without
// success. pi-subagents keeps such a run in memory only, so without it a
// /reload while the job goes on would drop its row from the tree.
const FOREGROUND_ENTRY = "dotfiles-herdr-foreground-run";
// Session entry naming a child this parent opened a tab for, so a /reload never
// opens it again (ChildTabs' `opened`). It names the parent's pane too: a session
// resumed in another pane can't adopt the old pane's tabs, so opens its own.
const CHILD_TAB_ENTRY = "dotfiles-herdr-child-tab";
// How long shutdown waits for a child-tab step in flight (tab create, viewer
// launch, tag: up to 5s + 5s + 1.5s), so it can't land after the next runtime starts.
const TAB_SHUTDOWN_MS = 12_000;
// The data of the session branch's entries of one custom type, oldest first.
const customData = (context, type) => (context.sessionManager.getBranch?.() ?? [])
  .filter(e => e.type === "custom" && e.customType === type).map(e => e.data);

// pi-subagents' config; {} when it has none or it can't be read.
function subagentConfig() {
  try {
    return JSON.parse(fs.readFileSync(path.join(agentDir(), "extensions/subagent/config.json"), "utf8")) ?? {};
  } catch { return {}; }
}

// Steer/stop in a child tab follow pi-subagents' own authority policy.
function viewerAuthority(config) {
  const policy = config.authorityPolicy ?? {};
  return { steer: (policy.steerRun ?? "auto") === "auto", stop: (policy.stopRun ?? "auto") === "auto" };
}

// pi-subagents' configured session folder, if any (also readable by viewers).
function defaultSessionDir(config) {
  const dir = config.defaultSessionDir;
  return typeof dir === "string" && dir ? dir.replace(/^~(?=$|\/)/, os.homedir()) : undefined;
}

// A Pi started from inside another (a bash tool, or a tmux server that tool
// starts) inherits HERDR_PANE_ID and would report into the outer Pi's pane.
// Its later, larger seq made Herdr drop every report the outer Pi sent after,
// so the pane kept whatever the inner Pi said last. Only the pane's own Pi
// reports: the one Herdr lists in the pane's foreground process group (Herdr
// lists the whole group, so a launcher that doesn't exec is fine; a Pi in tmux
// or in a bash tool's shell is in another group). If Herdr can't say (an older
// version, no answer), the first Pi to mark the pane's environment owns it:
// Pis started from inside it inherit the mark with another pid.
const OWNER_ENV = "DOTFILES_HERDR_PI_PID";
export async function ownsPane(call, pane, env = process.env, pid = process.pid) {
  let foreground = [];
  try {
    foreground = ((await call("pane.process_info", { pane_id: pane }))?.process_info?.foreground_processes ?? []).map(p => p.pid);
  } catch { /* decided by the environment below */ }
  const owner = foreground.length ? foreground.includes(pid) : !env[OWNER_ENV] || env[OWNER_ENV] === String(pid);
  if (owner) env[OWNER_ENV] = String(pid);
  return owner;
}

// The pi-coding-agent package of the running Pi, so a child tab's viewer draws
// with the same Pi version's components. Undefined falls back to the old viewer.
export function piPackageRoot(entry = process.argv[1]) {
  try {
    for (let dir = path.dirname(fs.realpathSync(entry)); dir !== path.dirname(dir); dir = path.dirname(dir)) {
      const manifest = path.join(dir, "package.json");
      if (fs.existsSync(manifest) && JSON.parse(fs.readFileSync(manifest, "utf8")).name === "@earendil-works/pi-coding-agent") return dir;
    }
  } catch { /* not started from a Pi install */ }
  return undefined;
}

// The node that runs pi-subagents' viewer in a child tab.
function viewerNode() {
  const onPath = (process.env.PATH ?? "").split(path.delimiter).map(dir => path.join(dir, "node")).find(file => {
    try { fs.accessSync(file, fs.constants.X_OK); return true; } catch { return false; }
  });
  const node = /^node(\.exe)?$/.test(path.basename(process.execPath)) ? process.execPath : onPath;
  if (!node) throw new Error("node not found for the subagent viewer");
  return node;
}

export default function (pi) {
  const socket = process.env.HERDR_SOCKET_PATH;
  const pane = process.env.HERDR_PANE_ID;
  if (process.env.HERDR_ENV !== "1" || !socket || !pane) return;
  const policy = new Supervision();
  const instance = randomUUID();
  let ctx;
  let root = false;
  const humanTools = new Set();
  const subscriptions = [];
  let timer;
  let sessionId;
  let sessionRef = {};
  // Herdr drops a report whose seq isn't above the last it took for the pane.
  // Following the clock means the owner always wins its pane back on its next
  // report, whatever another reporter sent before.
  let seq = Date.now() * 1000;
  const nextSeq = () => (seq = Math.max(seq + 1, Date.now() * 1000));
  let signature = "";
  let lastState;
  let lastRefresh = 0;
  let queued;
  let draining;
  let parentError = false;
  // When the parent's whole job last finished: the sidebar tree keeps a child
  // that failed, was paused or was stopped after it (treeTokens).
  let doneAt = 0;
  let wasFinished = false; // the job was finished at the last projection
  let treeChildren = []; // every child the last scan listed, foreground ones too
  let known; // the background children the last scan listed; unset until the first scan
  const channels = supervisorRoot();
  const asyncRoot = asyncRunsRoot();
  const nestedRoot = nestedRunsRoot();
  const eventsRoot = nestedEventsRoot();
  const foregroundRuns = new ForegroundRuns(); // the parent's own, from its tool events
  const runner = path.join(agentDir(), "local-packages/pi-subagents/inspector-runner.mjs");
  let tabs;
  let syncing; // the tabs.sync() pass in flight
  function setChildIssues(value) {
    if (policy.childIssues === value) return;
    policy.childIssues = value;
    if (root) pi.appendEntry(ISSUES_ENTRY, { childIssues: value });
  }
  // A foreground run of the parent's has ended. One that did not succeed
  // qualifies the finish (pi-subagents sends a completion event only for one
  // that was detached) and is recorded for a /reload.
  function foregroundEnded(child) {
    if (!hasChildIssue(child)) return;
    setChildIssues(true);
    if (root) pi.appendEntry(FOREGROUND_ENTRY, child);
  }
  let sessionFile;
  // Session label (topic.mjs): asked for on a prompt, at most TOPIC_ATTEMPTS times.
  let topicTries = 0;
  let topicPending = false;
  let topicUnclear = false; // the last prompt didn't say what the work is: ask again with the reply
  let lastPrompt = "";
  let retitle = 0; // polls left that send the title again; the last one renames tabs
  let renamer; // herdr-automatic-rename's engine, looked up once
  const call = (method, params) => request(socket, method, params);
  const metadata = (tokens) => call("pane.report_metadata", {
    pane_id: pane, source: "dotfiles:supervision", agent: "pi",
    applies_to_source: "herdr:pi", tokens, ttl_ms: 120_000, seq: nextSeq(),
  });
  const reportState = (state, message) => call("pane.report_agent", {
    pane_id: pane, source: "herdr:pi", agent: "pi", state, message, seq: nextSeq(), ...sessionRef,
  });
  const reportedBlocked = () => lastState?.startsWith('["blocked"');
  const identity = d => d.attention ? `${instance}:${d.attention}` : "";
  // The job has just finished: the rows the tree kept for it leave. The session
  // hears of it only when that clears a row (one entry per change, none per
  // startup or reload); a later finish that clears nothing needs no record.
  function jobFinished(now) {
    const kept = JSON.stringify(treeTokens(treeChildren, doneAt));
    doneAt = now;
    if (kept === JSON.stringify(treeTokens(treeChildren, doneAt))) return;
    // Unsaved, these rows would only show once more after a /reload mid-job.
    tryAppend(JOB_ENTRY, { doneAt });
  }
  // A session write that can't fail: for the poll timer and the tab pass, which
  // run outside any Pi handler, where an error ends Pi.
  function tryAppend(type, data) {
    try { pi.appendEntry(type, data); } catch { /* the session file can't be written */ }
  }
  // What to report now. The tree follows the policy's completion.
  function projection() {
    const now = Date.now();
    const finished = policy.finished(now);
    if (finished && !wasFinished) jobFinished(now);
    wasFinished = finished;
    return { ...policy.desired(now), tree: treeTokens(treeChildren, doneAt) };
  }

  function publish(force = false) {
    if (!root) return;
    const d = projection();
    const next = JSON.stringify(d);
    if (!force && signature === next) return;
    signature = next;
    queued = d;
    if (draining) return;
    draining = (async () => {
      while (queued && root) {
        const next = queued;
        queued = undefined;
        try {
          await metadata({ activity: clean(next.activity), "attention-id": identity(next) || null,
            "attention-title": next.title || null, "completion-title": next.completionTitle || null, ...next.tree });
          if (!root) break;
          const latest = projection();
          if (JSON.stringify(latest) !== JSON.stringify(next)) {
            queued = latest;
            continue; // Never announce a question answered during the API call.
          }
          // Metadata heartbeats must not create completion/state transitions.
          const stateKey = JSON.stringify([next.state, next.activity, identity(next)]);
          if (stateKey !== lastState) {
            // Herdr tells nobody of a second blocked. Work too short to have
            // been reported lies between an error and what blocked before it.
            if (next.state === "blocked" && policy.failed() && reportedBlocked()) {
              await reportState("working");
              lastState = '["working"]';
              if (!root) break;
              if (JSON.stringify(projection()) !== JSON.stringify(next)) {
                queued = projection();
                continue; // limit-resume has taken the error meanwhile, or it is over
              }
            }
            await reportState(next.state, clean(next.activity));
            lastState = stateKey;
          }
          // Herdr 0.9.5 plays NeedsAttention sounds even for an active pane.
          // Publish lifecycle state only: manual notifications would duplicate
          // the sound and cannot retract themselves when the question resolves.
          lastRefresh = Date.now();
          ctx?.ui.setStatus("herdr-supervision", undefined);
        } catch (error) {
          // Retry the latest projection on the next tick, never queue obsolete
          // transitions behind an unavailable server.
          signature = "";
          if (Date.now() - lastRefresh > 120_000) ctx?.ui.setStatus("herdr-supervision", "Herdr reporting unavailable");
        }
      }
    })().finally(() => {
      draining = undefined;
      if (queued && root) { signature = ""; publish(); }
    });
  }

  // Pi titles a named session "π - name - folder". herdr-automatic-rename names
  // the tab after the title, so send it without the folder: "pi:name".
  function showTopic() {
    const name = clean(pi.getSessionName(), 60);
    if (root && name) ctx?.ui.setTitle(`π - ${name}`);
  }
  // The plugin renames tabs on Herdr events, and a new terminal title isn't
  // one: the tab would keep its old name until you switched tabs or the agent
  // changed state. Run the plugin's naming pass directly, as its shell hooks do.
  async function renameTabs() {
    renamer ??= herdrCli(["plugin", "list", "--json"]).then(result => {
      const plugin = result?.plugins?.find(p => p.plugin_id === "herdr-automatic-rename" && p.enabled !== false);
      const engine = plugin?.plugin_root && path.join(plugin.plugin_root, "automatic-rename.sh");
      return engine && fs.existsSync(engine) ? engine : undefined;
    }).catch(() => undefined);
    const engine = await renamer;
    if (engine && root) await pi.exec("bash", [engine, "pane.agent_status_changed"], { timeout: 10_000 }).catch(() => {});
  }

  // What git says of a folder, for jobTopic; undefined outside git.
  async function gitOf(cwd) {
    const result = await pi.exec("git", ["-C", cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "--abbrev-ref", "HEAD"],
      { timeout: 5000 }).catch(() => undefined);
    const [gitDir, commonDir, branch] = result?.code === 0 ? result.stdout.trim().split("\n") : [];
    return branch ? { gitDir, commonDir, branch } : undefined;
  }

  // Name an unnamed session after its job, in a job's worktree, else after its
  // work; with no work to go on yet (`jobOnly`: a new session as it starts),
  // only after its job. A name you set with /name is kept.
  async function nameSession(context, reply, jobOnly = false) {
    if (!root || topicPending || topicTries >= TOPIC_ATTEMPTS || pi.getSessionName()) return;
    // The job-only look holds up no other: a first prompt can come while it runs.
    if (!jobOnly) topicPending = true;
    const session = sessionId;
    const job = jobTopic(await gitOf(context.cwd));
    if (job || jobOnly) {
      if (job && root && session === sessionId && !pi.getSessionName()) pi.setSessionName(job);
      if (!jobOnly) topicPending = false;
      return;
    }
    topicTries++;
    try {
      const first = (context.sessionManager.getBranch?.() ?? []).find(e => e.type === "message" && e.message?.role === "user");
      const topic = await generateTopic(context, {
        folder: path.basename(context.cwd), first: messageText(first?.message) || lastPrompt, latest: lastPrompt, reply,
      });
      topicUnclear = !topic;
      if (topic && root && session === sessionId && !pi.getSessionName()) pi.setSessionName(topic);
    } catch {
      topicUnclear = true; // offline or no credentials: the tab stays "pi"
    } finally {
      topicPending = false;
    }
  }

  // Read pi-subagents' files into the policy and the tree. Also run just
  // before a turn starts or settles, so the policy judges that moment by the
  // children as they are then, not as the last poll left them.
  function scan() {
    policy.requests = pendingRequests(channels, sessionId, policy.requests);
    foregroundRuns.forget(doneAt);
    // From status files and the parent's tool calls; then, under each
    // subagent among them, the runs only its events tell of.
    const recorded = [...scanChildren(asyncRoot, [sessionFile, sessionId], nestedRoot), ...foregroundRuns.list()];
    const all = [...recorded, ...nestedFromEvents(eventsRoot, recorded, doneAt, asyncRoot)];
    // Foreground runs (the parent's own, a foreground workflow's children, a
    // subagent's own) run inside a tool call of the parent or of a subagent:
    // they are in the tree, but neither count as background work nor get tabs.
    // One the parent detached from its call counts: nothing else holds the
    // parent. A subagent's own background subagents count too, so the job
    // waits for them. Neither gets a tab (ChildTabs.sync).
    const children = all.filter(c => !c.foreground || c.detached);
    const live = children.filter(c => isLive(c.state)).length;
    // A child that started and ended between two scans was never counted:
    // count it for a moment, so that its end is seen like any other.
    if (known && !live && children.some(c => !known.has(c.key))) policy.setChildren(1);
    known = new Set(children.map(c => c.key));
    policy.setChildren(live);
    treeChildren = all;
    return children;
  }

  function poll(children) {
    if (!root) return;
    if (retitle > 0) {
      showTopic();
      if (--retitle === 0 && pi.getSessionName()) void renameTabs();
    }
    children ??= scan();
    publish(Date.now() - lastRefresh >= 45_000);
    if (tabs && !syncing) {
      syncing = tabs.sync(children)
        .catch(() => {}).finally(() => { syncing = undefined; });
    }
  }

  async function herdrCli(args) {
    const bin = process.env.HERDR_BIN_PATH && fs.existsSync(process.env.HERDR_BIN_PATH) ? process.env.HERDR_BIN_PATH : "herdr";
    const result = await pi.exec(bin, args, { timeout: 5000, maxBuffer: 1_000_000 });
    if (result.code !== 0) throw new Error(result.stderr || `herdr ${args[0]} ${args[1]} failed`);
    return result.stdout.trim() ? JSON.parse(result.stdout).result : undefined;
  }

  async function startChildTabs(context) {
    if (!fs.existsSync(runner)) return; // pi-subagents not installed here
    const self = await call("pane.get", { pane_id: pane });
    const node = viewerNode();
    const piRoot = piPackageRoot();
    const config = subagentConfig();
    const authority = viewerAuthority(config);
    const sessionDir = defaultSessionDir(config);
    const opened = customData(context, CHILD_TAB_ENTRY).filter(d => d?.pane === pane && typeof d.key === "string").map(d => d.key);
    tabs = new ChildTabs({
      cli: herdrCli, rpc: call, workspace: self.pane.workspace_id, parentPane: pane, cwd: context.cwd,
      lookup: key => readChild(asyncRoot, key),
      opened, record: key => tryAppend(CHILD_TAB_ENTRY, { key, pane }),
      viewer: {
        launcher: path.join(HERE, "subagent-view.sh"),
        env: child => ({
          PI_SUBAGENT_VIEW_NODE: node, PI_SUBAGENT_VIEW_RUNNER: runner,
          PI_SUBAGENT_VIEW_ASYNC_DIR: child.asyncDir, PI_SUBAGENT_VIEW_RUN_ID: child.runId,
          PI_SUBAGENT_VIEW_INDEX: child.key.includes("#") ? String(child.index) : "",
          PI_SUBAGENT_VIEW_ROOTS: Buffer.from(JSON.stringify(viewerSessionRoots(child, sessionFile, sessionDir))).toString("base64"),
          PI_SUBAGENT_VIEW_STEER: String(authority.steer), PI_SUBAGENT_VIEW_STOP: String(authority.stop),
          PI_SUBAGENT_VIEW_TITLE: child.title || child.name,
          PI_SUBAGENT_VIEW_NAME: child.name,
          PI_SUBAGENT_VIEW_PI_ROOT: piRoot ?? "",
        }),
      },
    });
  }

  // Capture restored overlays even if pi-subagents' session_start handler runs
  // before ours. Headless children never reach the TUI-only activation below.
  subscriptions.push(pi.events.on("herdr:busy", data => { policy.setBusy(data?.active === true); publish(); }));
  // The pi package's limit-resume: until when it waits for a usage limit, or that it no longer does, and whether you ended it.
  subscriptions.push(pi.events.on("limit-resume:waiting", data => {
    if (data?.cancelled) policy.limitCancelled(); else policy.limitUntil = clean(data?.until, 20);
    publish();
  }));
  // Before the handler below, which reports: the run has ended by then.
  subscriptions.push(pi.events.on("subagent:foreground-complete", data => foregroundEnded(foregroundRuns.detachedEnded(data))));
  for (const name of ["subagent:async-complete", "subagent:foreground-complete"]) {
    subscriptions.push(pi.events.on(name, data => {
      if (hasChildIssue(data)) setChildIssues(true);
      publish();
    }));
  }
  pi.on("before_agent_start", (event, context) => {
    // A new task: not a message sent while children run or the parent wraps up.
    if (event.messageType === "user" && !policy.busyNow() && !policy.children && !policy.wrappingUp()) setChildIssues(false);
    if (event.messageType === "user" && typeof event.prompt === "string") {
      lastPrompt = event.prompt;
      void nameSession(context); // not awaited: never delays the turn
    }
  });
  // Pi has rewritten its title by the time this arrives. The next poll sends
  // ours once more and renames the tab.
  pi.on("session_info_changed", () => {
    if (!root) return;
    showTopic();
    retitle = 1;
  });
  // Deliberately do not map generic herdr:blocked notices to human attention:
  // pi-subagents uses those for parent-addressed coordination and slow tools.
  subscriptions.push(pi.events.on("rpiv:ask-user:blocked", data => {
    if (!root) return;
    policy.setHuman("questionnaire", data?.active === true);
    publish();
  }));
  pi.on("tool_execution_start", event => {
    if (event.toolName === "ask_user_question" || event.toolName === "quiz") humanTools.add(event.toolCallId);
    foregroundRuns.start(event);
  });
  pi.on("tool_execution_update", event => foregroundRuns.update(event));
  pi.on("ui_prompt_start", event => {
    // A fleet inspector is also custom UI, but isn't a question. The known
    // questionnaire/quiz tools have lifecycle coverage; ordinary native
    // confirm/select/input/editor dialogs are human prompts in their own right.
    if (!root || !policy.parentActive || (event.kind === "custom" && humanTools.size === 0)) return;
    policy.setHuman("ui", true);
    publish();
  });
  pi.on("ui_prompt_end", () => {
    if (!root) return;
    policy.setHuman("ui", false);
    publish();
  });
  pi.on("session_start", async (_event, context) => {
    if (context.mode !== "tui") return;
    // Refuse competing state authorities if setup was skipped or undone.
    if (!pi.getSettings().extensions?.includes("-extensions/herdr-agent-state.ts")) {
      context.ui.notify("Herdr supervision not enabled: run ~/.config/herdr/scripts/install-pi-supervision.py, then /reload", "warning");
      return;
    }
    if (!(await ownsPane(call, pane))) return;
    ctx = context;
    sessionId = context.sessionManager.getSessionId();
    known = undefined;
    const file = context.sessionManager.getSessionFile();
    sessionFile = file;
    sessionRef = file ? { agent_session_path: file } : { agent_session_id: sessionId };
    // Restore this task's child failures from the session, then record any that
    // arrived during startup (pi-subagents can deliver before this handler runs).
    const arrived = policy.childIssues;
    const saved = type => customData(context, type).at(-1);
    policy.childIssues = saved(ISSUES_ENTRY)?.childIssues === true;
    const savedDoneAt = saved(JOB_ENTRY)?.doneAt;
    doneAt = Number.isFinite(savedDoneAt) ? savedDoneAt : 0;
    // Those an earlier finished job left behind are dropped by the scan below.
    for (const child of customData(context, FOREGROUND_ENTRY)) if (typeof child?.key === "string") foregroundRuns.restore(child);
    wasFinished = false;
    // Read the children before anything is reported: an event that arrives
    // before the first poll must not find a job with live children finished.
    scan();
    root = true;
    if (arrived) setChildIssues(true);
    policy.parentActive = !context.isIdle();
    // A unique attention identity prevents a reloaded runtime's first question
    // from colliding with a dismissed question in the same terminal.
    await call("pane.report_agent_session", {
      pane_id: pane, source: "herdr:pi", agent: "pi", seq: nextSeq(),
      session_start_source: _event.reason, ...sessionRef,
    }).catch(() => {});
    await startChildTabs(context).catch(() => {
      context.ui.notify("Herdr child tabs unavailable this session", "warning");
    });
    // Pi sets its own title once more after a session loads, at a moment no
    // event marks: send ours on the next few polls.
    retitle = 3;
    // A session in a job's worktree takes the job's name now. A reloaded or
    // resumed one that already has a conversation is named from it now,
    // rather than at its next prompt.
    const messages = (context.sessionManager.getBranch?.() ?? []).filter(e => e.type === "message").map(e => e.message);
    lastPrompt = messageText(messages.findLast(m => m?.role === "user"));
    void nameSession(context, messageText(messages.findLast(m => m?.role === "assistant")), !lastPrompt);
    poll();
    timer = setInterval(poll, 1000);
    timer.unref?.();
  });
  pi.on("agent_start", () => {
    if (!root) return;
    parentError = false;
    const children = scan();
    policy.start();
    showTopic();
    poll(children);
  });
  pi.on("message_end", event => {
    if (root && event.message.role === "assistant") parentError = event.message.stopReason === "error";
  });
  pi.on("agent_settled", (event, context) => {
    if (!root || !context.isIdle()) return;
    const children = scan();
    policy.settled({ aborted: event.aborted, error: parentError, pending: context.hasPendingMessages() });
    if (topicUnclear && !event.aborted && !parentError) {
      const reply = (context.sessionManager.getBranch?.() ?? []).findLast(e => e.type === "message" && e.message?.role === "assistant");
      void nameSession(context, messageText(reply?.message));
    }
    poll(children);
  });
  pi.on("tool_execution_end", event => {
    humanTools.delete(event.toolCallId);
    foregroundEnded(foregroundRuns.end(event));
    if (!root) return;
    if (event.toolName === "ask_user_question") policy.setHuman("questionnaire", false);
    poll();
  });
  pi.on("session_shutdown", async () => {
    for (const unsubscribe of subscriptions) unsubscribe();
    if (!root) return;
    // Recorded while the session can be written, for the next runtime. Nothing
    // here may keep the rest of this shutdown from running.
    try {
      for (const child of foregroundRuns.detachedStopped()) foregroundEnded(child);
    } catch { /* a session write failed: the stop goes unrecorded */ }
    root = false;
    // Child tabs stay open; the next runtime adopts them. Finish a tab step in
    // flight first, so its tag lands before that runtime looks, then go silent.
    const closing = tabs;
    tabs = undefined;
    closing?.stop();
    clearInterval(timer);
    queued = undefined;
    const tabStep = syncing && new Promise(resolve => {
      const timeout = setTimeout(resolve, TAB_SHUTDOWN_MS);
      timeout.unref?.();
      syncing.finally(() => { clearTimeout(timeout); resolve(); });
    });
    await Promise.all([draining, tabStep]);
    closing?.halt();
    // The next runtime starts idle, and Herdr takes blocked to idle for a finish.
    if (reportedBlocked() || policy.failed()) await reportState("unknown").catch(() => {});
    await metadata({ activity: null, "attention-id": null, "attention-title": null, "completion-title": null,
      ...treeTokens([]) }).catch(() => {});
  });

  pi.registerShortcut("ctrl+shift+a", {
    description: "Inspect this session's subagent fleet (no model turn)",
    handler: async context => {
      if (context.mode !== "tui") return;
      if (!pi.getCommands().some(c => c.name === "subagents-fleet" && c.source === "extension")) {
        context.ui.notify("Fleet inspector unavailable; enable pi-subagents", "warning");
        return;
      }
      // Pi dispatches registered extension commands before its streaming
      // check. Never use deliverAs: that would queue text to the model.
      pi.sendUserMessage("/subagents-fleet", { expandPromptTemplates: true });
    },
  });
}
