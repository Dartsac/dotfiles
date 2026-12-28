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
  let command: (args: string, ctx: any) => Promise<void>;
  let status: string | undefined;
  let idle = true;
  const ctx = {
    mode,
    isIdle: () => idle,
    ui: { setStatus: (_id: string, text?: string) => { status = text; }, notify: (text: string) => { notices.push(text); } },
  };
  const emit = async (type: string, event: object = {}) => {
    for (const handler of handlers.get(type) ?? []) await handler({ type, ...event }, ctx);
  };
  limitResume({
    on: (type: string, handler: any) => handlers.set(type, [...(handlers.get(type) ?? []), handler]),
    registerCommand: (_name: string, options: any) => { command = options.handler; },
    sendMessage: (message: any, options: any) => { sent.push({ message, options }); },
  } as any);

  const reply = (message: object) => emit("message_end", { message: { role: "assistant", ...message } });
  return {
    sent, notices, emit,
    get status() { return status; },
    setIdle(value: boolean) { idle = value; },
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
