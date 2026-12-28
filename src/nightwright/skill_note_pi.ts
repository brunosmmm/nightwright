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

export default function (pi: ExtensionAPI) {
  // an error thrown from a tool_call handler would block the tool, so nothing may escape
  pi.on("tool_call", async (event, ctx) => {
    try {
      if (event.toolName !== "read") return;
      const { path } = event.input as { path?: string };
      await note({ session_id: ctx.sessionManager.getSessionId(), cwd: ctx.cwd, path });
    } catch {}
  });

  pi.on("input", async (event, ctx) => {
    try {
      if (!event.text.startsWith("/skill:")) return;
      await note({ session_id: ctx.sessionManager.getSessionId(), cwd: ctx.cwd, prompt: event.text });
    } catch {}
  });
}
