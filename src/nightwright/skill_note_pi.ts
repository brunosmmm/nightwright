// nightwright-managed: nw-skill-note (SPEC-0830). `nw skills install` overwrites this file.
// Tells `nw-skill-note pi` which skill files the session loads. Every failure is ignored.
import { spawn } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

function note(payload: object): Promise<void> {
  return new Promise((resolve) => {
    try {
      const child = spawn("nw-skill-note", ["pi"], { stdio: ["pipe", "ignore", "ignore"], timeout: 5000 });
      child.on("error", () => resolve());
      child.on("close", () => resolve());
      child.stdin.on("error", () => {});
      child.stdin.end(JSON.stringify(payload));
    } catch {
      resolve();
    }
  });
}

// the skills Pi says it loaded, as {name: file}, also those of its packages (SPEC-0841)
function loaded(pi: ExtensionAPI): { skills?: Record<string, string> } {
  try {
    return {
      skills: Object.fromEntries(
        pi.getCommands()
          .filter((command) => command.source === "skill")
          .map((command) => [command.name.replace(/^skill:/, ""), command.sourceInfo.path]),
      ),
    };
  } catch {
    return {};
  }
}

export default function (pi: ExtensionAPI) {
  // an error thrown from a tool_call handler would block the tool, so nothing may escape
  pi.on("tool_call", async (event, ctx) => {
    try {
      if (event.toolName !== "read") return;
      const { path } = event.input as { path?: string };
      await note({ session_id: ctx.sessionManager.getSessionId(), cwd: ctx.cwd, path, ...loaded(pi) });
    } catch {}
  });

  pi.on("input", async (event, ctx) => {
    try {
      if (!event.text.startsWith("/skill:")) return;
      const session_id = ctx.sessionManager.getSessionId();
      await note({ session_id, cwd: ctx.cwd, prompt: event.text, ...loaded(pi) });
    } catch {}
  });
}
