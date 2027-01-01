/**
 * limit-resume — continue by itself after a usage limit resets.
 *
 * Pi retries a failed request for a few minutes, then stops, and a session left alone stays
 * stopped long after the limit has reset. This waits for the reset and asks the model to continue.
 * The footer says when, and so does a "limit-resume:waiting" event to other extensions
 * ({ until } as shown, then { cancelled } once the wait is over: whether the owner ended it);
 * /limit-resume cancels. A wait does not survive /reload or a restart,
 * and a limit met while compacting a full context is not waited for.
 */
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

const NAME = "limit-resume";
const MINUTE = 60_000;
const LIMIT = /rate.?limit|usage.?limit|too many requests|overloaded|(?<![a-z0-9_])429(?![a-z0-9_])/i;
/** Limits that waiting does not lift: someone has to pay, or change a plan. */
const NEEDS_OWNER = /billing|insufficient_quota|quota exceeded|available balance|out of budget|extra usage|work(?:space|place)/i;
/** Waits when the provider gives no reset time, or the limit outlasts it; the last one repeats. */
const RETRY_MINUTES = [5, 10, 20, 30];
/** Counted from the first failure. Longer than Anthropic's and Codex's 5-hour windows, shorter than their weekly ones. */
const GIVE_UP_AFTER = 6 * 60 * MINUTE;
/** The clock is read this often instead of one long timer, which would stand still while the Mac sleeps. */
const CHECK_EVERY = 15_000;

/** `time`, unless no date is that far away: it would show as "Invalid Date". */
function validTime(time: number): number | undefined {
  return Number.isNaN(new Date(time).getTime()) ? undefined : time;
}

/** When the limit behind a 429 response resets, in ms since the epoch. */
function resetFromHeaders(headers: Record<string, string> = {}): number | undefined {
  // `retry-after` can be far shorter than the wait when the account's own limit is reached.
  if (headers["anthropic-ratelimit-unified-status"] === "rejected") {
    const reset = Number(headers["anthropic-ratelimit-unified-reset"]);
    if (reset > 0 && validTime(reset * 1000)) return reset * 1000;
  }
  const retryAfter = headers["retry-after"] ?? "";
  const seconds = Number(retryAfter);
  if (Number.isNaN(seconds)) return validTime(Date.parse(retryAfter));
  return seconds > 0 ? validTime(Date.now() + seconds * 1000) : undefined;
}

/** Codex sends no headers over its WebSocket, but its message can say "Try again in ~90 min." */
function resetFromText(text: string): number | undefined {
  const minutes = /try again in ~?(\d+) min/i.exec(text)?.[1];
  return minutes ? validTime(Date.now() + Number(minutes) * MINUTE) : undefined;
}

function clock(time: number): string {
  const day = new Date(time).toDateString() === new Date().toDateString() ? undefined : "short";
  return new Date(time).toLocaleString([], { weekday: day, hour: "2-digit", minute: "2-digit" });
}

export default function (pi: ExtensionAPI) {
  // Of the current run:
  let error: string | undefined; // what stopped it, if its last reply failed
  let limited = false; // whether its last response was a 429
  let reset: number | undefined; // from that response's headers
  // Since the last reply that succeeded, or the owner's last message:
  let firstFailure: number | undefined;
  let waits = 0;
  let timer: ReturnType<typeof setInterval> | undefined;
  let sent = false; // whether the wait's message is sent, and `timer` only watches for its turn

  function startCountAgain() {
    firstFailure = undefined;
    waits = 0;
  }

  /** `cancelled`: whether the owner ended the wait. Left out, nobody is told: a turn starts or the session ends, which they hear of themselves. Once the message is sent, the owner can no longer end it here. */
  function stopWaiting(ctx: ExtensionContext, cancelled?: boolean) {
    if (!timer || (sent && cancelled)) return;
    clearInterval(timer);
    timer = undefined;
    sent = false;
    if (cancelled !== undefined) pi.events.emit(`${NAME}:waiting`, { cancelled });
    try { ctx.ui.setStatus(NAME, undefined); } catch { /* the session is gone, and its footer with it */ }
  }

  function waitUntil(time: number, ctx: ExtensionContext) {
    stopWaiting(ctx);
    ctx.ui.setStatus(NAME, `Usage limit: continues at ${clock(time)} · /${NAME} cancels`);
    timer = setInterval(() => {
      // Outside any Pi handler an error ends Pi. A session that cannot be continued stays stopped instead.
      try {
        if (Date.now() < time || !ctx.isIdle()) return;
        clearInterval(timer);
        ctx.ui.setStatus(NAME, undefined);
        // Pi is busy from the message on, and may prepare the turn for long. The
        // wait is over at agent_start, or once Pi is idle again with none.
        timer = setInterval(() => {
          try {
            if (ctx.isIdle()) stopWaiting(ctx, false);
          } catch {
            stopWaiting(ctx, false);
          }
        }, CHECK_EVERY);
        timer.unref?.();
        sent = true;
        pi.sendMessage(
          { customType: NAME, content: "The provider's limit that stopped the last request should be over. Continue from where you stopped.", display: true },
          { triggerTurn: true },
        );
      } catch {
        stopWaiting(ctx, false);
      }
    }, CHECK_EVERY);
    timer.unref?.();
    pi.events.emit(`${NAME}:waiting`, { until: clock(time) });
  }

  pi.on("after_provider_response", (event) => {
    limited = event.status === 429;
    reset = limited ? resetFromHeaders(event.headers) : undefined;
  });

  pi.on("message_end", (event) => {
    if (event.message.role !== "assistant") return;
    const { stopReason, errorMessage } = event.message;
    error = stopReason === "error" ? errorMessage ?? "" : undefined;
    if (stopReason !== "error" && stopReason !== "aborted") startCountAgain();
  });
  pi.on("before_agent_start", (event) => {
    if (event.messageType === "user") startCountAgain();
  });

  pi.on("agent_settled", (event, ctx) => {
    if (ctx.mode !== "tui" || event.aborted) return;
    if (error === undefined || !(limited || LIMIT.test(error)) || NEEDS_OWNER.test(error)) return;
    const now = Date.now();
    firstFailure ??= now;
    const known = reset ?? resetFromText(error);
    const pause = RETRY_MINUTES[Math.min(waits, RETRY_MINUTES.length - 1)] * MINUTE;
    // The first reset time is trusted. If the limit is still there after it, the pauses apply too.
    const time = known !== undefined && waits === 0 ? known : Math.max(known ?? 0, now + pause);
    waits++;
    if (time > firstFailure + GIVE_UP_AFTER) {
      ctx.ui.notify(known !== undefined && known > now
        ? `The usage limit resets at ${clock(known)}. That is too far away to wait for: continue the session yourself.`
        : "The provider's limit has lasted for hours. Not trying again: continue the session yourself.", "warning");
      return;
    }
    // Every open session waits for the same reset. Spread them over a minute.
    waitUntil(time + (5 + Math.random() * 55) * 1000, ctx);
  });

  pi.on("agent_start", (_event, ctx) => {
    error = undefined;
    limited = false;
    reset = undefined;
    stopWaiting(ctx);
  });
  pi.on("model_select", (_event, ctx) => stopWaiting(ctx, true));
  pi.on("session_tree", (_event, ctx) => stopWaiting(ctx, true));
  pi.on("session_shutdown", (_event, ctx) => stopWaiting(ctx));

  pi.registerCommand(NAME, {
    description: "Cancel the wait for a usage limit to reset",
    handler: async (_args, ctx) => {
      ctx.ui.notify(sent ? "The message to continue is already sent. Escape stops its turn once it runs."
        : timer ? "Not continuing by itself." : "No wait to cancel.", "info");
      stopWaiting(ctx, true);
    },
  });
}
