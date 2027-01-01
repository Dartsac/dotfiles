import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import limitResume from "./index.ts";

const NOW = Date.UTC(2026, 11, 28, 12, 0, 0);
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

// As Pi 1.12 stores it (session of 2026-11-28).
const ANTHROPIC_429 = `429 {"type":"error","error":{"type":"rate_limit_error","message":"This request would exceed your account's rate limit. Please try again later."},"request_id":"req_011Cd"}`;
const CODEX_OVERLOADED = "Codex error: Our servers are currently overloaded. Please try again later.";
const GEMINI_QUOTA = `{"error":{"message":"You exceeded your current quota, please check your plan and billing details.","code":429}}`;

/** Load the extension into a stand-in for Pi with a clock the test moves. */
function load(t: TestContext, mode = "tui") {
  t.mock.timers.enable({ apis: ["setInterval", "Date"], now: NOW });
  const handlers = new Map<string, ((event: any, ctx: any) => any)[]>();
  const sent: { message: any; options: any }[] = [];
  const notices: string[] = [];
  const told: { until?: string; cancelled?: boolean }[] = [];
  let command: (args: string, ctx: any) => Promise<void>;
  let status: string | undefined;
  let idle = true;
  let broken: "ctx" | "send" | undefined;
  // Pi's own objects throw like this once their session has been replaced.
  const live = () => { if (broken === "ctx") throw new Error("This extension ctx is stale after session replacement or reload"); };
  const ctx = {
    mode,
    isIdle: () => { live(); return idle; },
    ui: { setStatus: (_id: string, text?: string) => { live(); status = text; }, notify: (text: string) => { live(); notices.push(text); } },
  };
  const emit = async (type: string, event: object = {}) => {
    for (const handler of handlers.get(type) ?? []) await handler({ type, ...event }, ctx);
  };
  limitResume({
    on: (type: string, handler: any) => handlers.set(type, [...(handlers.get(type) ?? []), handler]),
    events: { emit: (type: string, data: any) => { assert.equal(type, "limit-resume:waiting"); told.push(data); } },
    registerCommand: (_name: string, options: any) => { command = options.handler; },
    sendMessage: (message: any, options: any) => { if (broken) throw new Error("cannot send"); sent.push({ message, options }); },
  } as any);

  const reply = (message: object) => emit("message_end", { message: { role: "assistant", ...message } });
  return {
    sent, notices, told, emit,
    get status() { return status; },
    setIdle(value: boolean) { idle = value; },
    break(what: typeof broken) { broken = what; },
    cancel: () => command("", ctx),
    /** A run that ends on `errorMessage`, after a response with these headers. */
    async fail(errorMessage: string, headers?: Record<string, string>, aborted = false) {
      await emit("agent_start");
      if (headers) await emit("after_provider_response", { status: 429, headers });
      await reply({ stopReason: "error", errorMessage });
      await emit("agent_settled", { aborted });
    },
    async succeed() {
      await emit("agent_start");
      await emit("after_provider_response", { status: 200, headers: {} });
      await reply({ stopReason: "stop" });
      await emit("agent_settled", { aborted: false });
    },
    pass: (ms: number) => t.mock.timers.tick(ms),
  };
}

const rejected = (resetInMs: number) => ({
  "anthropic-ratelimit-unified-status": "rejected",
  "anthropic-ratelimit-unified-reset": String((NOW + resetInMs) / 1000),
  "retry-after": "20",
});

test("a run stopped by a limit continues once the limit resets, and not before", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(2 * HOUR));
  assert.match(pi.status ?? "", /\/limit-resume/);
  pi.pass(2 * HOUR - MINUTE);
  assert.equal(pi.sent.length, 0);
  pi.pass(3 * MINUTE);
  assert.equal(pi.sent.length, 1);
  assert.equal(pi.sent[0].options.triggerTurn, true);
  assert.match(pi.sent[0].message.content, /continue/i);
  assert.equal(pi.status, undefined);
  pi.pass(HOUR);
  assert.equal(pi.sent.length, 1);
});

test("other extensions hear until when it waits, and when the wait is over", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(2 * HOUR));
  assert.equal(pi.told.length, 1);
  assert.ok(pi.status?.includes(pi.told[0].until!), "the time the footer shows");
  await pi.cancel();
  assert.deepEqual(pi.told.slice(1), [{ cancelled: true }]);
  await pi.succeed();
  assert.equal(pi.told.length, 2, "nothing to end");
  for (const end of ["model_select", "session_tree"]) {
    await pi.fail(ANTHROPIC_429, rejected(2 * HOUR));
    await pi.emit(end);
    assert.deepEqual(pi.told.at(-1), { cancelled: true }, end);
  }
  for (const end of ["agent_start", "session_shutdown"]) {
    await pi.fail(ANTHROPIC_429, rejected(2 * HOUR));
    const before: number = pi.told.length;
    await pi.emit(end);
    assert.equal(pi.told.length, before, `${end} says it itself, maybe to others first: told now, they would take the wait for failed`);
  }
  await pi.fail(ANTHROPIC_429, rejected(HOUR));
  pi.break("send");
  pi.pass(2 * HOUR);
  assert.deepEqual(pi.told.at(-1), { cancelled: false }, "a resume that failed");
});

test("a resume that never starts ends the wait; one Pi is still preparing does not", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(HOUR));
  pi.pass(HOUR + 2 * MINUTE - 20_000);
  assert.equal(pi.sent.length, 1);
  assert.equal(pi.status, undefined);
  await pi.emit("agent_start");
  await pi.fail(ANTHROPIC_429, { "retry-after": "60" });
  const waiting = pi.told.length;
  while (pi.sent.length < 2) pi.pass(15_000);
  pi.setIdle(false); // Pi is busy from the message on: compacting, or in another extension's before_agent_start
  pi.pass(5 * MINUTE);
  assert.equal(pi.told.length, waiting, "not over yet");
  pi.setIdle(true); // the preparation failed: no agent_start, and nothing more to come
  pi.pass(MINUTE);
  assert.deepEqual(pi.told.slice(waiting), [{ cancelled: false }], "it did not start");
  assert.equal(pi.sent.length, 2, "and is not sent again");
});

test("a short throttle, with the account's limit not reached, waits for retry-after", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, { "anthropic-ratelimit-unified-status": "allowed", "anthropic-ratelimit-unified-reset": String((NOW + 4 * HOUR) / 1000), "retry-after": "120" });
  pi.pass(MINUTE);
  assert.equal(pi.sent.length, 0);
  pi.pass(3 * MINUTE);
  assert.equal(pi.sent.length, 1);
});

test("Codex says in its text how long to wait", async (t) => {
  const pi = load(t);
  await pi.fail("You have hit your ChatGPT usage limit (plus plan). Try again in ~90 min.");
  pi.pass(89 * MINUTE);
  assert.equal(pi.sent.length, 0);
  pi.pass(4 * MINUTE);
  assert.equal(pi.sent.length, 1);
});

test("with no reset time it tries after 5, 10, 20 and then every 30 minutes, and gives up after 6 hours", async (t) => {
  const pi = load(t);
  const waits: number[] = [];
  await pi.fail(CODEX_OVERLOADED);
  for (let minute = 0, since = 0; minute < 10 * 60; minute++) {
    const before = pi.sent.length;
    pi.pass(MINUTE);
    since++;
    if (pi.sent.length === before) continue;
    waits.push(since);
    since = 0;
    await pi.fail(CODEX_OVERLOADED);
  }
  // Each wait ends up to two minutes late: the random delay, then the next check of the clock.
  const expected = [5, 10, 20, ...Array(waits.length - 3).fill(30)];
  waits.forEach((wait, i) => assert.ok(wait >= expected[i] && wait <= expected[i] + 2, `wait ${i + 1}: ${wait} min`));
  const total = waits.reduce((a, b) => a + b, 0);
  assert.ok(total > 5 * 60 && total <= 6 * 60 + 2, `gave up after ${total} min`);
  assert.equal(pi.status, undefined);
  assert.equal(pi.notices.length, 1);
});

test("a header from an earlier failure does not time a later one", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(2 * HOUR));
  await pi.succeed();
  await pi.fail(CODEX_OVERLOADED);
  pi.pass(8 * MINUTE);
  assert.equal(pi.sent.length, 1);
});

test("a reset more than 6 hours away is named, not waited for", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(50 * HOUR));
  assert.equal(pi.status, undefined);
  assert.equal(pi.notices.length, 1);
  pi.pass(60 * HOUR);
  assert.equal(pi.sent.length, 0);
});

test("a successful reply starts the 6 hours again", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(4 * HOUR));
  pi.pass(4 * HOUR + 2 * MINUTE);
  await pi.succeed();
  await pi.fail(ANTHROPIC_429, rejected(9 * HOUR));
  pi.pass(5 * HOUR);
  assert.equal(pi.sent.length, 2);
});

for (const [name, error, aborted] of [
  ["a billing error", GEMINI_QUOTA, false],
  ["a limit only a workspace's admin can raise", "Codex error: subscription_sharing_workplace_individual_usage_limit_exceeded", false],
  ["another error", "400 invalid_request_error: messages.1: bad tool id toolu_429", false],
  ["a run the owner stopped", ANTHROPIC_429, true],
] as const) {
  test(`${name} is left alone`, async (t) => {
    const pi = load(t);
    await pi.fail(error, undefined, aborted);
    pi.pass(7 * HOUR);
    assert.equal(pi.sent.length, 0);
    assert.equal(pi.status, undefined);
  });
}

test("a subagent or print run does not wait", async (t) => {
  for (const mode of ["json", "print", "rpc"]) {
    const pi = load(t, mode);
    await pi.fail(ANTHROPIC_429, rejected(HOUR));
    pi.pass(2 * HOUR);
    assert.equal(pi.sent.length, 0, mode);
    t.mock.timers.reset();
  }
});

for (const event of ["agent_start", "model_select", "session_tree", "session_shutdown"]) {
  test(`${event} ends the wait`, async (t) => {
    const pi = load(t);
    await pi.fail(ANTHROPIC_429, rejected(HOUR));
    assert.ok(pi.status);
    await pi.emit(event);
    assert.equal(pi.status, undefined);
    pi.pass(2 * HOUR);
    assert.equal(pi.sent.length, 0);
  });
}

test("/limit-resume cancels the wait", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(HOUR));
  assert.ok(pi.status);
  await pi.cancel();
  assert.equal(pi.status, undefined);
  pi.pass(2 * HOUR);
  assert.equal(pi.sent.length, 0);
});

test("once the message to continue is sent, neither /limit-resume nor another model ends the wait", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(HOUR));
  while (pi.sent.length < 1) pi.pass(15_000);
  pi.setIdle(false); // Pi prepares the turn, and nothing here stops it
  const told = pi.told.length;
  await pi.cancel();
  assert.match(pi.notices.at(-1)!, /already sent/);
  await pi.emit("model_select");
  assert.equal(pi.told.length, told);
  pi.setIdle(true); // the preparation failed
  pi.pass(MINUTE);
  assert.deepEqual(pi.told.slice(told), [{ cancelled: false }]);
});

test("a compaction running at the reset is waited for", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(HOUR));
  pi.setIdle(false);
  pi.pass(HOUR + 5 * MINUTE);
  assert.equal(pi.sent.length, 0);
  pi.setIdle(true);
  pi.pass(MINUTE);
  assert.equal(pi.sent.length, 1);
});

test("a Mac that slept through the reset continues soon after waking", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(HOUR));
  // Asleep, the wall clock moves and timers do not.
  t.mock.timers.setTime(NOW + 5 * HOUR);
  pi.pass(MINUTE);
  assert.equal(pi.sent.length, 1);
});

test("a limit known only by the response's status is waited for", async (t) => {
  const pi = load(t);
  // Codex over HTTP: Pi's own error text names no limit.
  await pi.fail("Server requested 7200s retry delay (max: 60s)", { "retry-after": "7200" });
  pi.pass(119 * MINUTE);
  assert.equal(pi.sent.length, 0);
  pi.pass(3 * MINUTE);
  assert.equal(pi.sent.length, 1);
});

test("a failure after the limit, in a later run, is not taken for one", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, rejected(HOUR));
  await pi.fail("terminated: read ECONNRESET");
  pi.pass(7 * HOUR);
  assert.equal(pi.sent.length, 0);
});

test("retry-after can be a date", async (t) => {
  const pi = load(t);
  await pi.fail(ANTHROPIC_429, { "retry-after": new Date(NOW + 2 * HOUR).toUTCString() });
  pi.pass(2 * HOUR - MINUTE);
  assert.equal(pi.sent.length, 0);
  pi.pass(3 * MINUTE);
  assert.equal(pi.sent.length, 1);
});

test("a limit that outlasts its reset time is tried less and less often, and not for ever", async (t) => {
  const pi = load(t);
  const expired = rejected(HOUR);
  await pi.fail(ANTHROPIC_429, expired);
  for (let minute = 0, sent = 0; minute < 24 * 60; minute++) {
    pi.pass(MINUTE);
    if (pi.sent.length === sent) continue;
    sent = pi.sent.length;
    await pi.fail(ANTHROPIC_429, expired);
  }
  // At the reset, 10 and 20 minutes later, then every 30 minutes until the 6 hours are over.
  assert.ok(pi.sent.length >= 10 && pi.sent.length <= 12, `${pi.sent.length} tries`);
  assert.equal(pi.notices.length, 1);
});

test("a message from the owner starts the 6 hours again; the extension's own does not", async (t) => {
  for (const [start, resumes] of [[{ messageType: "user", prompt: "continue" }, true], [{ messageType: "custom", message: { customType: "limit-resume" } }, false]] as const) {
    const pi = load(t);
    await pi.fail(ANTHROPIC_429, rejected(50 * HOUR));
    pi.pass(8 * HOUR);
    await pi.emit("before_agent_start", start);
    await pi.fail(ANTHROPIC_429, rejected(9 * HOUR));
    pi.pass(HOUR + 2 * MINUTE);
    assert.equal(pi.sent.length, resumes ? 1 : 0, start.messageType);
    t.mock.timers.reset();
  }
});

// Pi exits on an error thrown from a timer, so none may leave it.
for (const what of ["ctx", "send"] as const) {
  test(`a resume that cannot happen (${what}) does not end Pi, and is not repeated`, async (t) => {
    const pi = load(t);
    await pi.fail(ANTHROPIC_429, rejected(HOUR));
    pi.break(what);
    assert.doesNotThrow(() => pi.pass(2 * HOUR));
    pi.break(undefined);
    pi.pass(2 * HOUR);
    assert.equal(pi.sent.length, 0);
  });
}

test("a response without headers, or with nonsense in them, is tried again like one with no reset time", async (t) => {
  for (const headers of [
    undefined,
    {},
    { "retry-after": "soon" },
    { "retry-after": "-5" },
    { "anthropic-ratelimit-unified-status": "rejected" },
    { "anthropic-ratelimit-unified-status": "rejected", "anthropic-ratelimit-unified-reset": "NaN" },
    { "anthropic-ratelimit-unified-status": "rejected", "anthropic-ratelimit-unified-reset": "1e300" },
    { "retry-after": "1e300" },
  ]) {
    const pi = load(t);
    await pi.emit("agent_start");
    await pi.emit("after_provider_response", { status: 429, headers });
    await pi.emit("message_end", { message: { role: "assistant", stopReason: "error", errorMessage: ANTHROPIC_429 } });
    await pi.emit("agent_settled", { aborted: false });
    assert.doesNotMatch(`${pi.status} ${pi.notices}`, /invalid|nan|undefined,/i, JSON.stringify(headers));
    pi.pass(4 * MINUTE);
    assert.equal(pi.sent.length, 0, JSON.stringify(headers));
    pi.pass(4 * MINUTE);
    assert.equal(pi.sent.length, 1, JSON.stringify(headers));
    t.mock.timers.reset();
  }
});

test("no order of events throws, or sends twice without a new stop in between", async (t) => {
  let seed = 1;
  const pick = <T>(items: readonly T[]): T => items[(seed = (seed * 48271) % 2147483647) % items.length];
  for (let round = 0; round < 2000; round++) {
    const pi = load(t);
    const steps: string[] = [];
    let settled = 0;
    for (let i = 0; i < 25; i++) {
      const step = pick(["agent_start", "response", "reply", "agent_settled", "agent_settled", "before_agent_start", "model_select", "session_tree", "session_shutdown", "cancel", "break", "mend", "busy", "idle", "pass", "pass"] as const);
      steps.push(step);
      try {
        if (step === "response") await pi.emit("after_provider_response", { status: pick([200, 429, 429, 500, 529]), headers: pick([undefined, {}, rejected(HOUR), rejected(-HOUR), rejected(90 * HOUR), { "retry-after": "x" }]) });
        else if (step === "reply") await pi.emit("message_end", { message: { role: pick(["assistant", "assistant", "user"]), stopReason: pick(["stop", "error", "error", "aborted", "length", "toolUse"]), errorMessage: pick([undefined, "", ANTHROPIC_429, CODEX_OVERLOADED, GEMINI_QUOTA]) } });
        else if (step === "agent_settled") { settled++; await pi.emit(step, { aborted: pick([true, false, false]) }); }
        else if (step === "before_agent_start") await pi.emit(step, { messageType: pick(["user", "custom"]) });
        else if (step === "cancel") await pi.cancel();
        else if (step === "break") pi.break(pick(["ctx", "send"]));
        else if (step === "mend") pi.break(undefined);
        else if (step === "busy" || step === "idle") pi.setIdle(step === "idle");
        else if (step === "pass") pi.pass(pick([MINUTE, HOUR, 7 * HOUR]));
        else await pi.emit(step);
      } catch (error) {
        // Pi reports an error a handler throws. Only a dead session's own ctx may cause one, and never from the timer.
        if (step === "pass" || !/stale/.test(String(error))) assert.fail(`${steps.join(" > ")}: ${error}`);
      }
      assert.ok(pi.sent.length <= settled, steps.join(" > "));
    }
    t.mock.timers.reset();
  }
});
