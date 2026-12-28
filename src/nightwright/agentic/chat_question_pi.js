// SPEC-0838: Pi's way into `nw-question-guard`. `nw skills install` copies this file to
// <agent dir>/extensions/nw-question-guard.js. When a turn of a terminal chat ends with a request
// for a decision that is not on the dashboard, the run is continued once with the guard's reason.
// Node built-ins only. Anything that goes wrong does nothing.
import { execFile } from "node:child_process";

const COMMAND = "nw-question-guard";
const TIMEOUT_MS = 2000;

function lastAssistantText(entries) {
  for (let i = entries.length - 1; i >= 0; i--) {
    const message = entries[i]?.type === "message" ? entries[i].message : undefined;
    if (message?.role !== "assistant") continue;
    const content = message.content;
    if (typeof content === "string") return content;
    return (content ?? []).filter((part) => part?.type === "text").map((part) => part.text).join("\n\n");
  }
  return "";
}

// The guard's stdout, or "" for a missing command, a non-zero exit or a timeout.
function ask(payload) {
  return new Promise((resolve) => {
    const child = execFile(COMMAND, [], { timeout: TIMEOUT_MS, killSignal: "SIGKILL" },
      (error, stdout) => resolve(error ? "" : stdout));
    child.stdin?.on("error", () => {});
    child.stdin?.end(JSON.stringify(payload));
  });
}

export default function (pi) {
  let continued = false; // from a continuation we asked for until the run has settled

  pi.on("agent_settled", () => {
    continued = false;
  });

  pi.on("agent_before_settle", async (event, ctx) => {
    try {
      if (ctx.mode !== "tui") return;
      const text = lastAssistantText(ctx.sessionManager.getBranch());
      if (!text.trim()) return;
      const said = JSON.parse(await ask({
        hook_event_name: "Stop",
        session_id: ctx.sessionManager.getSessionId(),
        cwd: ctx.cwd,
        last_assistant_message: text,
        stop_hook_active: continued,
      }));
      if (said?.decision !== "block" || typeof said.reason !== "string") return;
      continued = true;
      return {
        entries: [
          ...event.entries,
          { type: "custom_message", customType: COMMAND, content: said.reason, display: true },
        ],
        continue: true,
      };
    } catch {
      return;
    }
  });
}
