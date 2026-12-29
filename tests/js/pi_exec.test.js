"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");
const { pathToFileURL } = require("node:url");

const PI_EXEC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "pi_exec.mjs");

const TASK_BODY = "task text";

function layout(over = {}) {
  const runDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-run-"));
  const worktree = fs.mkdtempSync(path.join(os.tmpdir(), "pi-wt-"));
  const doc = {
    pi_provider: "anthropic",
    pi_id: "claude-sonnet-4-6",
    pi_thinking: "high",
    read_only: false,
    cwd: worktree,
    persona: "implementer",
    system_append: "INVARIANT",
    json_schema: { type: "object", properties: { status: { type: "string" } } },
    ...over,
  };
  fs.writeFileSync(path.join(runDir, "request.json"), JSON.stringify(doc));
  fs.writeFileSync(path.join(runDir, "prompt.md"), `${TASK_BODY}\n\nINVARIANT`);
  return runDir;
}

function worktreeCwd(runDir) {
  return JSON.parse(fs.readFileSync(path.join(runDir, "request.json"), "utf8")).cwd;
}

function loadExecute() {
  return import(PI_EXEC).then((m) => m.execute);
}

function chunksToLines(chunks) {
  return chunks.join("").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l));
}

function stubSession(over = {}) {
  const subs = [];
  const session = {
    state: {
      messages: over.messages ?? [
        {
          role: "assistant",
          stopReason: "stop",
          content: [{ type: "text", text: '{"status":"done","summary":"ok"}' }],
          usage: over.usage ?? { cost: { total: 0.02 } },
        },
      ],
    },
    subscribe(fn) {
      subs.push(fn);
      for (const ev of over.events ?? []) fn(ev);
      return () => {};
    },
    prompt: async (msg, ...extra) => {
      over.promptCalls = (over.promptCalls ?? 0) + 1;
      over.promptText = msg;
      over.promptExtra = extra;
      if (over.promptHook) over.promptHook();
      if (over.promptReject) throw over.promptReject;
      return undefined;
    },
    dispose() {
      over.disposed = true;
    },
    abort: over.abort ?? (() => {}),
    sessionId: "sess-1",
  };
  session._emit = (ev) => subs.forEach((fn) => fn(ev));
  return session;
}

const SENTINEL = "pi-test-secret-key-xyzzy-999";

function stubPi(over = {}) {
  const session = stubSession(over);
  const model = over.model ?? {
    provider: "anthropic",
    id: "claude-sonnet-4-6",
    cost: over.modelCost ?? { input: 1, output: 1, cacheRead: 0, cacheWrite: 0 },
  };
  const runtime = {
    getModel: (provider, id) => {
      over.getModelCall = { provider, id };
      return over.noModel ? null : model;
    },
    checkAuth: async () => (over.auth === false ? null : { type: "api_key", source: "ANTHROPIC_API_KEY" }),
    getAuth: async () =>
      over.getAuth ?? {
        auth: { apiKey: SENTINEL },
      },
  };
  const pi = {
    ModelRuntime: {
      create: async (opts) => {
        over.modelRuntimeCreate = opts;
        return runtime;
      },
    },
    SettingsManager: {
      inMemory: (settings, opts) => {
        over.settingsCall = { settings, opts };
        return { tag: "in-memory-settings" };
      },
    },
    SessionManager: {
      inMemory: (cwd) => {
        over.sessionCwd = cwd;
        over.sessionManagerObj = { getHeader: () => ({ id: "sess-1" }), tag: "in-memory-session" };
        return over.sessionManagerObj;
      },
    },
    DefaultResourceLoader: class {
      constructor(opts) {
        this.opts = opts;
        over.loaderOpts = opts;
      }
      async reload() {}
    },
    createAgentSession: async (opts) => {
      over.createSessionCalls = (over.createSessionCalls ?? 0) + 1;
      over.createOpts = opts;
      return { session };
    },
  };
  return { pi, session, runtime, over };
}

// SPEC-0891: the sign-in resolves with `getAuth`; later calls (secret collection) throw.
function afterSignIn(message) {
  let calls = 0;
  return async () => {
    calls += 1;
    if (calls === 1) return {};
    throw new Error(message);
  };
}

test("execute: in-memory session, settings, loader flags, appendSystemPrompt", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const doc = JSON.parse(fs.readFileSync(path.join(runDir, "request.json"), "utf8"));
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi, over } = stubPi();
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 0);
  const wt = worktreeCwd(runDir);
  assert.notEqual(runDir, wt);
  assert.equal(over.sessionCwd, wt);
  assert.equal(over.createSessionCalls, 1);
  assert.equal(over.promptCalls, 1);
  assert.equal(over.createOpts.cwd, wt);
  assert.equal(over.promptExtra.length, 0);
  for (const [k, v] of Object.entries(over.createOpts)) {
    if (typeof v === "function" && /approval|permission/i.test(k)) {
      assert.fail(`unexpected session callback ${k}`);
    }
  }
  assert.deepEqual(over.settingsCall, {
    settings: { cacheWarming: "off", compaction: { enabled: false } },
    opts: { projectTrusted: false },
  });
  assert.equal(typeof over.loaderOpts.agentsFilesOverride, "function");
  assert.notEqual(over.loaderOpts.agentDir, runDir);
  assert.ok(over.loaderOpts.agentDir);
  assert.equal(over.loaderOpts.noExtensions, true);
  assert.equal(over.loaderOpts.noSkills, true);
  assert.equal(over.loaderOpts.noPromptTemplates, true);
  assert.equal(over.loaderOpts.noThemes, true);
  assert.equal(over.loaderOpts.noContextFiles, true);
  assert.deepEqual(over.loaderOpts.appendSystemPrompt, ["INVARIANT"]);
  assert.equal(over.createOpts.thinkingLevel, "high");
  assert.deepEqual(over.createOpts.tools, ["read", "bash", "edit", "write"]);
  assert.equal(over.createOpts.settingsManager.tag, "in-memory-settings");
  assert.equal(over.loaderOpts.settingsManager, over.createOpts.settingsManager);
  assert.equal(over.createOpts.jsonSchema, undefined);
  assert.equal(over.createOpts.responseFormat, undefined);
  assert.equal(over.createOpts.schema, undefined);
  assert.equal(over.createOpts.json_schema, undefined);
  const inside = path.join(wt, "AGENTS.md");
  fs.writeFileSync(inside, "# in-worktree agents\n");
  const outside = path.join(path.dirname(wt), "parent-AGENTS.md");
  fs.writeFileSync(outside, "# outside\n");
  const parentAgents = path.join(path.dirname(wt), "AGENTS.md");
  fs.writeFileSync(parentAgents, "# parent agents\n");
  const filtered = over.loaderOpts.agentsFilesOverride({ agentsFiles: [] });
  assert.equal(filtered.agentsFiles.length, 1);
  assert.equal(filtered.agentsFiles[0].path, inside);
  assert.equal(filtered.agentsFiles[0].content.trim(), "# in-worktree agents");
  assert.ok(!filtered.agentsFiles.some((f) => f.path === outside));
  assert.ok(!filtered.agentsFiles.some((f) => f.path === parentAgents));
  const secretOutside = fs.mkdtempSync(path.join(os.tmpdir(), "pi-secret-"));
  const secretFile = path.join(secretOutside, "secret-AGENTS.md");
  fs.writeFileSync(secretFile, "outside secret");
  fs.unlinkSync(inside);
  const linkInside = path.join(wt, "AGENTS.md");
  fs.symlinkSync(secretFile, linkInside);
  const symlinkFiltered = over.loaderOpts.agentsFilesOverride({ agentsFiles: [] });
  assert.equal(symlinkFiltered.agentsFiles.length, 0);
  assert.ok(over.disposed);
  assert.equal(over.createOpts.sessionManager, over.sessionManagerObj);
  const resultLine = chunksToLines(out.chunks).at(-1);
  assert.equal(resultLine.type, "result");
  assert.equal(resultLine.subtype, "success");
  assert.equal(resultLine.session_id, "sess-1");
  const prompt = over.promptText;
  assert.ok(prompt.includes(TASK_BODY));
  const taskIdx = prompt.indexOf(TASK_BODY);
  const footerIdx = prompt.indexOf("Reply with a single JSON object");
  assert.ok(taskIdx >= 0 && footerIdx > taskIdx);
  assert.equal((prompt.match(/INVARIANT/g) || []).length, 1);
  assert.ok(prompt.includes("Reply with a single JSON object"));
  const schemaBody = JSON.stringify(doc.json_schema, null, 2);
  assert.equal((prompt.match(new RegExp(schemaBody.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g")) || []).length, 1);
});

test("execute: getModel and thinking from request fields", async () => {
  const execute = await loadExecute();
  const runDir = layout({
    pi_provider: "openai",
    pi_id: "gpt-5",
    pi_thinking: "low",
  });
  const custom = { provider: "openai", id: "gpt-5", cost: { input: 1 } };
  const { pi, over } = stubPi({ model: custom });
  await execute(runDir, {
    out: { write() {} },
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.deepEqual(over.getModelCall, { provider: "openai", id: "gpt-5" });
  assert.equal(over.createOpts.thinkingLevel, "low");
});

test("execute: read-only tools", async () => {
  const execute = await loadExecute();
  const runDir = layout({ read_only: true });
  const { pi, over } = stubPi();
  await execute(runDir, {
    out: { write() {} },
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.deepEqual(over.createOpts.tools, ["read", "grep", "find", "ls"]);
});

test("execute: toolResult message_end emits user tool_result line", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const toolEv = {
    type: "message_end",
    message: {
      role: "toolResult",
      toolCallId: "call-abc",
      isError: false,
      content: [{ type: "text", text: "file contents here" }],
    },
  };
  const { pi } = stubPi({
    events: [toolEv],
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "done" }],
        usage: { cost: { total: 0.01 } },
      },
    ],
    modelCost: { input: 1 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: { getModel: () => ({ cost: { input: 1 } }), checkAuth: async () => ({}), getAuth: async () => ({}) },
  });
  const lines = chunksToLines(out.chunks);
  const tr = lines.find((l) => l.type === "user");
  assert.deepEqual(tr, {
    type: "user",
    message: {
      role: "user",
      content: [
        {
          type: "tool_result",
          tool_use_id: "call-abc",
          content: "file contents here",
          is_error: false,
        },
      ],
    },
  });
  const last = lines.at(-1);
  assert.equal(last.type, "result");
  assert.equal(last.subtype, "success");
  assert.equal(last.total_cost_usd, 0.01);
});

test("execute: toolResult with text and image blocks emits placeholder not bytes", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const imageBytes = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ";
  const note = "Read image file: photo.png";
  const toolEv = {
    type: "message_end",
    message: {
      role: "toolResult",
      toolCallId: "call-img",
      isError: false,
      content: [
        { type: "text", text: note },
        { type: "image", mimeType: "image/png", data: imageBytes },
      ],
    },
  };
  const { pi } = stubPi({ events: [toolEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: { getModel: () => ({ cost: { input: 1 } }), checkAuth: async () => ({}), getAuth: async () => ({}) },
  });
  const tr = chunksToLines(out.chunks).find((l) => l.type === "user");
  assert.ok(tr, "expected tool_result user line");
  assert.equal(tr.message.content[0].tool_use_id, "call-img");
  assert.equal(
    tr.message.content[0].content,
    `${note}[image omitted]`,
  );
  assert.ok(!out.chunks.join("").includes(imageBytes));
});

test("execute: toolResult with string content", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const toolEv = {
    type: "message_end",
    message: {
      role: "toolResult",
      toolCallId: "call-str",
      isError: false,
      content: "plain string body",
    },
  };
  const { pi } = stubPi({ events: [toolEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: { getModel: () => ({ cost: { input: 1 } }), checkAuth: async () => ({}), getAuth: async () => ({}) },
  });
  const tr = chunksToLines(out.chunks).find((l) => l.type === "user");
  assert.equal(tr.message.content[0].content, "plain string body");
});

test("execute: schema footer preserves dollar signs", async () => {
  const execute = await loadExecute();
  const runDir = layout({
    json_schema: {
      type: "object",
      properties: { note: { type: "string", description: "use $9.99 style" } },
    },
  });
  const { pi, over } = stubPi();
  await execute(runDir, {
    out: { write() {} },
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.match(over.promptText, /\$9\.99/);
});

test("execute: createAgentSession throw writes is_error", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const session = stubSession();
  const pi = {
    ModelRuntime: {
      create: async () => ({
        getModel: () => ({ cost: { input: 1 } }),
        checkAuth: async () => ({}),
        getAuth: async () => ({}),
      }),
    },
    SettingsManager: { inMemory: () => ({}) },
    SessionManager: { inMemory: () => ({ getHeader: () => ({ id: "s" }) }) },
    DefaultResourceLoader: class {
      async reload() {}
    },
    createAgentSession: async () => {
      throw new Error("boom");
    },
  };
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 1);
  const last = chunksToLines(out.chunks).at(-1);
  assert.equal(last.type, "result");
  assert.equal(last.is_error, true);
  assert.match(last.result, /session failed/);
});

async function runGacPemScrubTest(piProvider) {
  const execute = await loadExecute();
  const runDir = layout({ pi_provider: piProvider, pi_id: "test-model" });
  const email = `${piProvider}-svc@test.invalid`;
  const pemSecret = "super-secret-pem-line-abcdefghij";
  const gacPath = path.join(os.tmpdir(), `pi-gac-esc-${piProvider}-${process.pid}.json`);
  const onDisk =
    `{"client_email":"${email}","private_key":"-----BEGIN PRIVATE KEY-----\\n${pemSecret}\\n-----END PRIVATE KEY-----\\n"}`;
  fs.writeFileSync(gacPath, onDisk);
  const parsedPem = JSON.parse(onDisk).private_key;
  const escapedSlice = onDisk.match(/"private_key"\s*:\s*"((?:[^"\\]|\\.)*)"/)[1];
  const prev = process.env.GOOGLE_APPLICATION_CREDENTIALS;
  process.env.GOOGLE_APPLICATION_CREDENTIALS = gacPath;
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [
          {
            type: "text",
            text: `parsed ${parsedPem} raw ${escapedSlice} ${email}`,
          },
        ],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: {
        getModel: () => ({ cost: { input: 1 } }),
        checkAuth: async () => ({}),
        getAuth: async () => ({}),
      },
    });
    const blob = out.chunks.join("");
    assert.ok(blob.includes(email));
    assert.ok(!blob.includes(pemSecret));
    assert.ok(!blob.includes(parsedPem));
    assert.ok(!blob.includes(escapedSlice));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prev === undefined) delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
    else process.env.GOOGLE_APPLICATION_CREDENTIALS = prev;
    try {
      fs.rmSync(gacPath, { force: true });
    } catch {
      /* ignore */
    }
  }
}

test("execute: GAC escaped PEM scrubbed on gemini, client_email kept", async () => {
  await runGacPemScrubTest("gemini");
});

test("execute: GAC escaped PEM scrubbed on google and google-vertex", async () => {
  await runGacPemScrubTest("google");
  await runGacPemScrubTest("google-vertex");
});

test("execute: anthropic run keeps google-vertex env path project location", async () => {
  const saPath = "/home/user/sa.json";
  const project = "my-gcp-project-id";
  const location = "us-central1";
  const authDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-auth-vertex-"));
  fs.writeFileSync(
    path.join(authDir, "auth.json"),
    JSON.stringify({
      "google-vertex": {
        type: "api_key",
        env: {
          GOOGLE_APPLICATION_CREDENTIALS: saPath,
          GOOGLE_CLOUD_PROJECT: project,
          GOOGLE_CLOUD_LOCATION: location,
        },
      },
    }),
  );
  const prevAgentDir = process.env.PI_CODING_AGENT_DIR;
  process.env.PI_CODING_AGENT_DIR = authDir;
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const verdict = JSON.stringify({
    status: "done",
    summary: `${saPath} ${project} ${location}`,
  });
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: verdict }],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: {
        getModel: () => ({ cost: { input: 1 } }),
        checkAuth: async () => ({}),
        getAuth: async () => ({}),
      },
    });
    const blob = out.chunks.join("");
    assert.ok(blob.includes(saPath));
    assert.ok(blob.includes(project));
    assert.ok(blob.includes(location));
  } finally {
    if (prevAgentDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR = prevAgentDir;
  }
});

test("execute: google-vertex ADC authorized_user refresh scrubbed, client_email kept", async () => {
  const execute = await loadExecute();
  const runDir = layout({ pi_provider: "google-vertex", pi_id: "gemini-2.5" });
  const email = "adc-user@test.invalid";
  const refresh = "adc-refresh-token-value-xx";
  const fakeHome = fs.mkdtempSync(path.join(os.tmpdir(), "pi-home-"));
  const gcloudDir = path.join(fakeHome, ".config", "gcloud");
  fs.mkdirSync(gcloudDir, { recursive: true });
  fs.writeFileSync(
    path.join(gcloudDir, "application_default_credentials.json"),
    JSON.stringify({ type: "authorized_user", client_email: email, refresh_token: refresh }),
  );
  const prevHome = process.env.HOME;
  const prevGac = process.env.GOOGLE_APPLICATION_CREDENTIALS;
  process.env.HOME = fakeHome;
  delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: `adc ${email} tok ${refresh}` }],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: {
        getModel: () => ({ cost: { input: 1 } }),
        checkAuth: async () => ({}),
        getAuth: async () => ({ env: {} }),
      },
    });
    const blob = out.chunks.join("");
    assert.ok(blob.includes(email));
    assert.ok(!blob.includes(refresh));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prevHome === undefined) delete process.env.HOME;
    else process.env.HOME = prevHome;
    if (prevGac === undefined) delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
    else process.env.GOOGLE_APPLICATION_CREDENTIALS = prevGac;
  }
});

test("execute: GAC client_email not scrubbed on anthropic", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const email = "svc-acct-test@example.invalid";
  const gacPath = path.join(os.tmpdir(), `pi-gac-${process.pid}.json`);
  fs.writeFileSync(
    gacPath,
    JSON.stringify({
      client_email: email,
      private_key: "secret-private-key-material-xyz",
    }),
  );
  const prev = process.env.GOOGLE_APPLICATION_CREDENTIALS;
  process.env.GOOGLE_APPLICATION_CREDENTIALS = gacPath;
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const verdict = JSON.stringify({ status: "done", summary: `from ${email}` });
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: verdict }],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: { getModel: () => ({ cost: { input: 1 } }), checkAuth: async () => ({}), getAuth: async () => ({}) },
    });
    const blob = out.chunks.join("");
    assert.ok(blob.includes(email));
  } finally {
    if (prev === undefined) delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
    else process.env.GOOGLE_APPLICATION_CREDENTIALS = prev;
    try {
      fs.rmSync(gacPath, { force: true });
    } catch {
      /* ignore */
    }
  }
});

test("execute: tilde GAC path loads PEM for scrubbing", async () => {
  const execute = await loadExecute();
  const runDir = layout({ pi_provider: "gemini", pi_id: "gemini-2.5" });
  const fakeHome = fs.mkdtempSync(path.join(os.tmpdir(), "pi-home-gac-"));
  const keysDir = path.join(fakeHome, "keys");
  fs.mkdirSync(keysDir, { recursive: true });
  const pemSecret = "tilde-gac-pem-secret-abcdefghij";
  const privateKey = `-----BEGIN PRIVATE KEY-----\n${pemSecret}\n-----END PRIVATE KEY-----\n`;
  const saPath = path.join(keysDir, "sa.json");
  fs.writeFileSync(
    saPath,
    JSON.stringify({
      client_email: "tilde@test.invalid",
      private_key: privateKey,
    }),
  );
  const prevHome = process.env.HOME;
  const prevGac = process.env.GOOGLE_APPLICATION_CREDENTIALS;
  process.env.HOME = fakeHome;
  process.env.GOOGLE_APPLICATION_CREDENTIALS = "~/keys/sa.json";
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: `leak ${privateKey}` }],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: {
        getModel: () => ({ cost: { input: 1 } }),
        checkAuth: async () => ({}),
        getAuth: async () => ({ env: {} }),
      },
    });
    const blob = out.chunks.join("");
    assert.ok(!blob.includes(pemSecret));
    assert.ok(!blob.includes(privateKey.trim()));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prevHome === undefined) delete process.env.HOME;
    else process.env.HOME = prevHome;
    if (prevGac === undefined) delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
    else process.env.GOOGLE_APPLICATION_CREDENTIALS = prevGac;
  }
});

test("execute: getAuth env GAC path loads PEM for scrubbing", async () => {
  const execute = await loadExecute();
  const runDir = layout({ pi_provider: "google", pi_id: "gemini-2.5" });
  const saPath = path.join(os.tmpdir(), `pi-getauth-gac-${process.pid}.json`);
  const pemSecret = "getauth-gac-pem-secret-abcdefghij";
  const privateKey = `-----BEGIN PRIVATE KEY-----\n${pemSecret}\n-----END PRIVATE KEY-----\n`;
  fs.writeFileSync(
    saPath,
    JSON.stringify({
      client_email: "getauth@test.invalid",
      private_key: privateKey,
    }),
  );
  const prevGac = process.env.GOOGLE_APPLICATION_CREDENTIALS;
  delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: `leak ${privateKey}` }],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: {
        getModel: () => ({ cost: { input: 1 } }),
        checkAuth: async () => ({}),
        getAuth: async () => ({ env: { GOOGLE_APPLICATION_CREDENTIALS: saPath } }),
      },
    });
    const blob = out.chunks.join("");
    assert.ok(!blob.includes(pemSecret));
    assert.ok(!blob.includes(privateKey.trim()));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prevGac === undefined) delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
    else process.env.GOOGLE_APPLICATION_CREDENTIALS = prevGac;
    try {
      fs.rmSync(saPath, { force: true });
    } catch {
      /* ignore */
    }
  }
});

test("execute: auth.json GAC path loads PEM for scrubbing", async () => {
  const execute = await loadExecute();
  const runDir = layout({ pi_provider: "gemini", pi_id: "gemini-2.5" });
  const saPath = path.join(os.tmpdir(), `pi-authjson-gac-${process.pid}.json`);
  const pemSecret = "authjson-gac-pem-secret-abcdefghij";
  const privateKey = `-----BEGIN PRIVATE KEY-----\n${pemSecret}\n-----END PRIVATE KEY-----\n`;
  const refresh = "authjson-refresh-token-value";
  fs.writeFileSync(
    saPath,
    JSON.stringify({
      client_email: "authjson@test.invalid",
      private_key: privateKey,
      refresh_token: refresh,
    }),
  );
  const authDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-auth-gac-"));
  fs.writeFileSync(
    path.join(authDir, "auth.json"),
    JSON.stringify({
      gemini: {
        type: "api_key",
        env: { GOOGLE_APPLICATION_CREDENTIALS: saPath },
      },
    }),
  );
  const prevAgentDir = process.env.PI_CODING_AGENT_DIR;
  const prevGac = process.env.GOOGLE_APPLICATION_CREDENTIALS;
  process.env.PI_CODING_AGENT_DIR = authDir;
  delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: `leak ${privateKey} tok ${refresh}` }],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: {
        getModel: () => ({ cost: { input: 1 } }),
        checkAuth: async () => ({}),
        getAuth: afterSignIn("force auth.json"),
      },
    });
    const blob = out.chunks.join("");
    assert.ok(!blob.includes(pemSecret));
    assert.ok(!blob.includes(privateKey.trim()));
    assert.ok(!blob.includes(refresh));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prevAgentDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR = prevAgentDir;
    if (prevGac === undefined) delete process.env.GOOGLE_APPLICATION_CREDENTIALS;
    else process.env.GOOGLE_APPLICATION_CREDENTIALS = prevGac;
    try {
      fs.rmSync(saPath, { force: true });
    } catch {
      /* ignore */
    }
  }
});

test("execute: ANTHROPIC_API_KEY env only scrubbed from stdout and stderr", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const envKey = "sk-ant-api03-env-only-scrub-needle";
  const prev = process.env.ANTHROPIC_API_KEY;
  process.env.ANTHROPIC_API_KEY = envKey;
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const err = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    getAuth: async () => ({}),
    checkAuth: async () => ({ type: "api_key", source: "ANTHROPIC_API_KEY" }),
    promptReject: new Error(`auth failed: ${envKey}`),
  });
  try {
    const code = await execute(runDir, {
      out,
      err,
      importPi: async () => pi,
      modelRuntime: await pi.ModelRuntime.create(),
    });
    assert.equal(code, 1);
    const blob = out.chunks.join("") + err.chunks.join("");
    assert.ok(!blob.includes(envKey));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prev === undefined) delete process.env.ANTHROPIC_API_KEY;
    else process.env.ANTHROPIC_API_KEY = prev;
  }
});

test("execute: bedrock AWS_WEB_IDENTITY_TOKEN_FILE contents scrubbed", async () => {
  const execute = await loadExecute();
  const runDir = layout({ pi_provider: "amazon-bedrock", pi_id: "anthropic.claude-3-5-sonnet" });
  const witSecret = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9-bedrock-web-id";
  const witPath = path.join(os.tmpdir(), `pi-wit-${process.pid}.jwt`);
  fs.writeFileSync(witPath, witSecret);
  const prevWit = process.env.AWS_WEB_IDENTITY_TOKEN_FILE;
  process.env.AWS_WEB_IDENTITY_TOKEN_FILE = witPath;
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    getAuth: async () => ({}),
    checkAuth: async () => ({ type: "web_identity" }),
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: `leak ${witSecret}` }],
        usage: { cost: { total: 0.01 } },
      },
    ],
    modelCost: { input: 1 },
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: await pi.ModelRuntime.create(),
    });
    const blob = out.chunks.join("");
    assert.ok(!blob.includes(witSecret));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prevWit === undefined) delete process.env.AWS_WEB_IDENTITY_TOKEN_FILE;
    else process.env.AWS_WEB_IDENTITY_TOKEN_FILE = prevWit;
    try {
      fs.rmSync(witPath, { force: true });
    } catch {
      /* ignore */
    }
  }
});

test("execute: anthropic identity token file scrubbed", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const fakeHome = fs.mkdtempSync(path.join(os.tmpdir(), "pi-home-id-"));
  const tokenDir = path.join(fakeHome, "fed");
  fs.mkdirSync(tokenDir, { recursive: true });
  const tokenSecret = "anthropic-workload-identity-token-xyzzy";
  fs.writeFileSync(path.join(tokenDir, "token"), tokenSecret);
  const prevHome = process.env.HOME;
  const prevId = process.env.ANTHROPIC_IDENTITY_TOKEN_FILE;
  process.env.HOME = fakeHome;
  process.env.ANTHROPIC_IDENTITY_TOKEN_FILE = "~/fed/token";
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    getAuth: async () => ({ auth: {}, env: { ANTHROPIC_IDENTITY_TOKEN_FILE: "~/fed/token" } }),
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: `leak ${tokenSecret}` }],
        usage: { cost: { total: 0.01 } },
      },
    ],
  });
  try {
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: await pi.ModelRuntime.create(),
    });
    const blob = out.chunks.join("");
    assert.ok(!blob.includes(tokenSecret));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prevHome === undefined) delete process.env.HOME;
    else process.env.HOME = prevHome;
    if (prevId === undefined) delete process.env.ANTHROPIC_IDENTITY_TOKEN_FILE;
    else process.env.ANTHROPIC_IDENTITY_TOKEN_FILE = prevId;
  }
});

test("execute: assistant tool_use in stream", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const asstEv = {
    type: "message_end",
    message: {
      role: "assistant",
      content: [
        { type: "text", text: "reading" },
        { type: "toolCall", id: "t1", name: "read", arguments: { path: "x" } },
      ],
    },
  };
  const { pi } = stubPi({ events: [asstEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const lines = chunksToLines(out.chunks);
  const asst = lines.find((l) => l.type === "assistant");
  assert.deepEqual(asst, {
    type: "assistant",
    message: {
      role: "assistant",
      content: [
        { type: "text", text: "reading" },
        { type: "tool_use", id: "t1", name: "read", input: { path: "x" } },
      ],
    },
  });
});

test("execute: stopReason length is success exit 0", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const verdict = '{"status":"done","summary":"ok"}';
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "length",
        content: [{ type: "text", text: verdict }],
        usage: { cost: { total: 0 } },
      },
    ],
    modelCost: { input: 1 },
  });
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 0);
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.type, "result");
  assert.equal(last.subtype, "success");
  assert.equal(last.is_error, false);
  assert.equal(last.result, verdict);
});

test("execute: scrub auth.token only", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const err = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    getAuth: { auth: { token: SENTINEL } },
    promptReject: new Error(`boom ${SENTINEL}`),
  });
  const code = await execute(runDir, {
    out,
    err,
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 1);
  assert.ok(!out.chunks.join("").includes(SENTINEL));
  assert.ok(!err.chunks.join("").includes(SENTINEL));
});

test("execute: scrub OAuth header value only", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const bearer = `Bearer ${SENTINEL}`;
  const { pi } = stubPi({
    getAuth: { auth: { headers: { Authorization: bearer } } },
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: `echo ${bearer}` }],
        usage: { cost: { total: 0.01 } },
      },
    ],
    modelCost: { input: 1 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const blob = out.chunks.join("");
  assert.ok(!blob.includes(SENTINEL));
  assert.ok(!blob.includes(bearer));
});

test("execute: prompt failure scrubs sentinel from stdout and stderr", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const err = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({ promptReject: new Error(`provider failed: ${SENTINEL}`) });
  const code = await execute(runDir, {
    out,
    err,
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 1);
  const blob = out.chunks.join("") + err.chunks.join("");
  assert.ok(!blob.includes(SENTINEL));
  assert.ok(blob.includes("[redacted]"));
});

test("execute: prompt failure scrubs secret learned during prompt", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const err = { chunks: [], write(s) { this.chunks.push(s); } };
  const LATE = "oauth-late-refresh-token-abcdef";
  let getAuthCalls = 0;
  const runtime = {
    getModel: () => ({ cost: { input: 1 } }),
    checkAuth: async () => ({ type: "oauth" }),
    getAuth: async () => {
      getAuthCalls += 1;
      if (getAuthCalls === 1) return { auth: { apiKey: SENTINEL } };
      return { auth: { accessToken: LATE } };
    },
  };
  const { pi } = stubPi({
    promptReject: new Error(`refresh failed: ${LATE}`),
  });
  const code = await execute(runDir, {
    out,
    err,
    importPi: async () => pi,
    modelRuntime: runtime,
  });
  assert.equal(code, 1);
  assert.ok(getAuthCalls >= 2);
  const blob = out.chunks.join("") + err.chunks.join("");
  assert.ok(!blob.includes(LATE));
  assert.ok(!blob.includes(SENTINEL));
});

test("execute: no credential does not call prompt", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  let prompted = false;
  const { pi, session } = stubPi({ auth: false });
  session.prompt = async () => {
    prompted = true;
  };
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: { getModel: () => ({}), checkAuth: async () => null, getAuth: async () => null },
  });
  assert.equal(code, 1);
  assert.equal(prompted, false);
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.is_error, true);
});

test("execute: unknown model does not call prompt", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  let prompted = false;
  const { pi, session } = stubPi({ noModel: true });
  session.prompt = async () => {
    prompted = true;
  };
  const code = await execute(runDir, {
    out: { write() {} },
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: { getModel: () => null, checkAuth: async () => ({}), getAuth: async () => ({}) },
  });
  assert.equal(code, 1);
  assert.equal(prompted, false);
});

test("execute: stopReason aborted is error exit 1", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const err = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "aborted",
        content: [{ type: "text", text: "stopped" }],
        usage: { cost: { total: 0 } },
      },
    ],
  });
  const code = await execute(runDir, {
    out,
    err,
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 1);
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.is_error, true);
  assert.equal(last.subtype, "error");
});

test("execute: agent stopReason error writes stderr and exits 1", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const err = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "error",
        errorMessage: "rate limited",
        content: [],
        usage: { cost: { total: 0 } },
      },
    ],
  });
  const code = await execute(runDir, {
    out,
    err,
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 1);
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.is_error, true);
  assert.ok(err.chunks.join("").includes("rate limited"));
});

test("execute: priced cost sum ignores tool_result without usage", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const toolEv = {
    type: "message_end",
    message: {
      role: "toolResult",
      toolCallId: "t",
      isError: false,
      content: [{ type: "text", text: "ok" }],
    },
  };
  const { pi } = stubPi({
    events: [toolEv],
    messages: [
      { role: "assistant", stopReason: "stop", content: [{ type: "text", text: "a" }],
        usage: { cost: { total: 0.01 } } },
      { role: "toolResult", content: [{ type: "text", text: "ignored" }] },
      { role: "user", content: [{ type: "text", text: "nudge" }] },
      { role: "assistant", stopReason: "stop", content: [{ type: "text", text: "done" }],
        usage: { cost: { total: 0.02 } } },
    ],
    modelCost: { input: 1 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, 0.03);
});

test("execute: usage sums cache fields and Claude aliases", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "a" }],
        usage: { input: 1, output: 2, cacheRead: 3, cacheWrite: 4, cost: { total: 0.01 } },
      },
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "b" }],
        usage: { input: 10, output: 20, cacheRead: 30, cacheWrite: 40, cost: { total: 0.02 } },
      },
    ],
    modelCost: { input: 1 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.usage.input_tokens, 11);
  assert.equal(last.usage.output_tokens, 22);
  assert.equal(last.usage.cache_read_tokens, 33);
  assert.equal(last.usage.cache_write_tokens, 44);
  assert.equal(last.usage.cache_read_input_tokens, 33);
  assert.equal(last.usage.cache_creation_input_tokens, 44);
});

test("execute: priced sum zero stored as 0", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { cost: { total: 0, totalFromProvider: true } },
      },
    ],
    modelCost: { input: 1 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, 0);
});

test("execute: unpriced catalog leaves total_cost_usd null", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { cost: { total: 0 } },
      },
    ],
    modelCost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, null);
  assert.ok(last.usage.input_tokens >= 0);
});

test("execute: missing usage.cost.total nulls total_cost_usd", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { input: 10, output: 5 },
      },
    ],
    modelCost: { input: 1 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, null);
  assert.equal(last.usage.input_tokens, 10);
});

test("execute: startup import failure does not call prompt", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => {
      throw new Error("no package");
    },
  });
  assert.equal(code, 1);
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.is_error, true);
});

test("assistant event with U+2028 in tool input is one JSON line", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const asstEv = {
    type: "message_end",
    message: {
      role: "assistant",
      content: [
        {
          type: "toolCall",
          id: "1",
          name: "read",
          arguments: { note: "a\u2028b" },
        },
      ],
    },
  };
  const { pi } = stubPi({ events: [asstEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const raw = out.chunks.find((c) => c.includes("tool_use"));
  assert.ok(raw);
  assert.equal(raw.trimEnd().split("\n").length, 1);
  assert.ok(raw.includes("\u2028") || raw.includes("\\u2028"));
});

test("tier catalog rate yields numeric total_cost_usd", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { cost: { total: 0.05 } },
      },
    ],
    modelCost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, tiers: [{ inputTokensAbove: 0, input: 2 }] },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, 0.05);
});

async function assertPricedCatalogCost(modelCost, expectedUsd) {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { cost: { total: expectedUsd } },
      },
    ],
    modelCost,
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, expectedUsd);
}

test("execute: output-only catalog rate yields total_cost_usd", async () => {
  await assertPricedCatalogCost({ input: 0, output: 2, cacheRead: 0, cacheWrite: 0 }, 0.07);
});

test("execute: cacheRead-only catalog rate yields total_cost_usd", async () => {
  await assertPricedCatalogCost({ input: 0, output: 0, cacheRead: 1.5, cacheWrite: 0 }, 0.08);
});

test("execute: cacheWrite-only catalog rate yields total_cost_usd", async () => {
  await assertPricedCatalogCost({ input: 0, output: 0, cacheRead: 0, cacheWrite: 3 }, 0.09);
});

test("execute: tier output rate yields total_cost_usd", async () => {
  await assertPricedCatalogCost(
    { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, tiers: [{ inputTokensAbove: 0, output: 2 }] },
    0.06,
  );
});

test("execute: tier cacheRead rate yields total_cost_usd", async () => {
  await assertPricedCatalogCost(
    { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, tiers: [{ inputTokensAbove: 0, cacheRead: 2 }] },
    0.04,
  );
});

test("execute: parallel toolResult same ms both emit", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const ts = 1;
  const events = [
    {
      type: "message_end",
      message: {
        role: "toolResult",
        toolCallId: "a",
        timestamp: ts,
        content: [{ type: "text", text: "one" }],
      },
    },
    {
      type: "message_end",
      message: {
        role: "toolResult",
        toolCallId: "b",
        timestamp: ts,
        content: [{ type: "text", text: "two" }],
      },
    },
  ];
  const { pi } = stubPi({ events });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const lines = chunksToLines(out.chunks).filter((l) => l.type === "user");
  assert.equal(lines.length, 2);
});

test("execute: thinking block is not written to stdout", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const thinkingSentinel = "secret chain of thought";
  const asstEv = {
    type: "message_end",
    message: {
      role: "assistant",
      content: [
        { type: "thinking", thinking: thinkingSentinel },
        { type: "text", text: '{"status":"done"}' },
      ],
    },
  };
  const { pi } = stubPi({ events: [asstEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const blob = out.chunks.join("");
  assert.ok(!blob.includes(thinkingSentinel));
  const lines = chunksToLines(out.chunks).filter((l) => l.type === "assistant");
  assert.equal(lines[0].message.content.length, 1);
  assert.equal(lines[0].message.content[0].type, "text");
  const last = JSON.parse(out.chunks.at(-1));
  assert.ok(!String(last.result).includes(thinkingSentinel));
});

test("execute: long verdict redacts without length cap", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const padding = "x".repeat(2100);
  const verdictObj = { status: "done", summary: "ok", padding, secret: SENTINEL };
  const verdict = JSON.stringify(verdictObj);
  assert.ok(verdict.length > 2000);
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: verdict }],
        usage: { cost: { total: 0.01 } },
      },
    ],
    modelCost: { input: 1 },
    getAuth: { auth: { apiKey: SENTINEL } },
  });
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 0);
  const last = JSON.parse(out.chunks.at(-1));
  assert.ok(last.result.length > 2000);
  assert.ok(last.result.includes("[redacted]"));
  assert.ok(!last.result.includes(SENTINEL));
  const parsed = JSON.parse(last.result);
  assert.equal(parsed.status, "done");
  assert.equal(parsed.secret, "[redacted]");
});

test("execute: all-zero catalog with totalFromProvider stores 0", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { cost: { total: 0, totalFromProvider: true } },
      },
    ],
    modelCost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, 0);
});

test("execute: no assistant message leaves total_cost_usd null", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [],
    events: [
      {
        type: "message_end",
        message: {
          role: "assistant",
          stopReason: "error",
          errorMessage: "fail",
          content: [],
        },
      },
    ],
  });
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  assert.equal(code, 1);
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, null);
});

test("execute: ModelRuntime.create uses modelsPath null without deps", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi, over } = stubPi();
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
  });
  assert.deepEqual(over.modelRuntimeCreate, { modelsPath: null });
});

test("execute: catalog-priced zero without totalFromProvider stores 0", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { cost: { total: 0 } },
      },
    ],
    modelCost: { input: 0.000003, output: 0, cacheRead: 0, cacheWrite: 0 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, 0);
});

test("execute: sparse unpriced catalog leaves total_cost_usd null", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "x" }],
        usage: { cost: { total: 0 } },
      },
    ],
    modelCost: {},
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, null);
});

test("execute: stream lines scrub assistant text secrets", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const asstEv = {
    type: "message_end",
    message: {
      role: "assistant",
      content: [{ type: "text", text: `leaked ${SENTINEL} here` }],
    },
  };
  const { pi } = stubPi({ events: [asstEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const blob = out.chunks.join("");
  assert.ok(!blob.includes(SENTINEL));
  assert.ok(blob.includes("[redacted]"));
});

test("execute: pre-stringify redact hides quote backslash newline in stream", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const nasty = 'pi-key"slash\\' + "\n" + "tail";
  const jsonFragment = JSON.stringify(nasty).slice(1, -1);
  const asstEv = {
    type: "message_end",
    message: {
      role: "assistant",
      content: [
        { type: "text", text: nasty },
        { type: "toolCall", id: "w1", name: "write", input: { body: nasty } },
      ],
    },
  };
  const toolEv = {
    type: "message_end",
    message: {
      role: "toolResult",
      toolCallId: "w1",
      isError: false,
      content: [{ type: "text", text: nasty }],
    },
  };
  let getAuthCalls = 0;
  const runtime = {
    getModel: () => ({ cost: { input: 1 } }),
    checkAuth: async () => ({}),
    getAuth: async () => {
      getAuthCalls += 1;
      return { auth: { apiKey: nasty } };
    },
  };
  const { pi } = stubPi({ events: [asstEv, toolEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: runtime,
  });
  const blob = out.chunks.join("");
  assert.ok(!blob.includes(nasty));
  assert.ok(!blob.includes(jsonFragment));
  assert.ok(blob.includes("[redacted]"));
  assert.ok(getAuthCalls >= 2);
  for (const line of blob.trim().split("\n")) {
    assert.doesNotThrow(() => JSON.parse(line));
  }
});

test("probeProviders: missing credential lists missing and does not call model", async () => {
  const { probeProviders } = await import(PI_EXEC);
  let modelCalls = 0;
  const runtime = {
    checkAuth: async (p) => (p === "anthropic" ? { type: "api_key" } : null),
    getAuth: async (p) => (p === "anthropic" ? { auth: { apiKey: SENTINEL } } : undefined),
    completeSimple: async () => {
      modelCalls += 1;
      return {};
    },
  };
  const rec = await probeProviders(["anthropic", "openai"], {
    importPi: async () => ({ ModelRuntime: { create: async () => runtime } }),
  });
  assert.equal(rec.ok, false);
  assert.deepEqual(rec.missing, ["openai"]);
  assert.equal(rec.error, null);
  assert.equal(modelCalls, 0);
  assert.ok(!JSON.stringify(rec).includes(SENTINEL));
});

test("probeProviders: import failure sets error and ok false", async () => {
  const { probeProviders } = await import(PI_EXEC);
  const rec = await probeProviders(["anthropic"], {
    importPi: async () => {
      throw new Error("no package");
    },
  });
  assert.equal(rec.ok, false);
  assert.ok(rec.error);
});

test("execute: assistant without usage object nulls total_cost_usd", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi } = stubPi({
    messages: [
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: "a" }],
        usage: { cost: { total: 0.01 } },
      },
      {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: '{"status":"done"}' }],
      },
    ],
    modelCost: { input: 1 },
  });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
  });
  const last = JSON.parse(out.chunks.at(-1));
  assert.equal(last.total_cost_usd, null);
});

test("execute: scrubs auth.json key access refresh env when getAuth throws", async () => {
  const ACCESS = "pi-oauth-access-token-xy";
  const REFRESH = "pi-oauth-refresh-token-zz";
  const KEY = "pi-api-key-other-provider";
  const ENVSECRET = "pi-cf-env-secret-qq";
  const authDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-auth-"));
  fs.writeFileSync(
    path.join(authDir, "auth.json"),
    JSON.stringify({
      anthropic: { type: "oauth", access: ACCESS, refresh: REFRESH, expires: 1 },
      cloudflare: { type: "api_key", key: KEY, env: { CF_API_TOKEN: ENVSECRET } },
    }),
  );
  const prevAgentDir = process.env.PI_CODING_AGENT_DIR;
  process.env.PI_CODING_AGENT_DIR = authDir;
  try {
    const execute = await loadExecute();
    const runDir = layout();
    const out = { chunks: [], write(s) { this.chunks.push(s); } };
    const err = { chunks: [], write(s) { this.chunks.push(s); } };
    const runtime = {
      getModel: () => ({ cost: { input: 1 } }),
      checkAuth: async () => ({ type: "oauth", source: "ANTHROPIC_API_KEY" }),
      getAuth: afterSignIn("getAuth failed"),
    };
    const { pi } = stubPi({
      messages: [
        {
          role: "assistant",
          stopReason: "stop",
          content: [
            {
              type: "text",
              text: `leaked ${REFRESH} env ${ENVSECRET} key ${KEY}`,
            },
          ],
          usage: { cost: { total: 0.01 } },
        },
      ],
    });
    await execute(runDir, {
      out,
      err,
      importPi: async () => pi,
      modelRuntime: runtime,
    });
    const blob = out.chunks.join("") + err.chunks.join("");
    assert.ok(!blob.includes(REFRESH));
    assert.ok(!blob.includes(ENVSECRET));
    assert.ok(!blob.includes(KEY));
    assert.ok(!blob.includes(ACCESS));
    assert.ok(blob.includes("[redacted]"));
  } finally {
    if (prevAgentDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR = prevAgentDir;
  }
});

test("execute: auth.json env scrubs credential keys only, not project id", async () => {
  const SECRET = "pi-env-api-token-secret";
  const PROJECT = "surviving-project-id-12";
  const authDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-auth-mix-"));
  fs.writeFileSync(
    path.join(authDir, "auth.json"),
    JSON.stringify({
      anthropic: { type: "oauth", access: "oauth-access-xy", refresh: "oauth-ref-zz", expires: 1 },
      "google-vertex": {
        type: "api_key",
        env: { CF_API_TOKEN: SECRET, GOOGLE_CLOUD_PROJECT: PROJECT },
      },
    }),
  );
  const prevAgentDir = process.env.PI_CODING_AGENT_DIR;
  process.env.PI_CODING_AGENT_DIR = authDir;
  try {
    const execute = await loadExecute();
    const runDir = layout();
    const out = { chunks: [], write(s) { this.chunks.push(s); } };
    const runtime = {
      getModel: () => ({ cost: { input: 1 } }),
      checkAuth: async () => ({ type: "oauth" }),
      getAuth: afterSignIn("getAuth failed"),
    };
    const { pi } = stubPi({
      messages: [
        {
          role: "assistant",
          stopReason: "stop",
          content: [
            {
              type: "text",
              text: `mix ${SECRET} proj ${PROJECT}`,
            },
          ],
          usage: { cost: { total: 0.01 } },
        },
      ],
    });
    await execute(runDir, {
      out,
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: runtime,
    });
    const blob = out.chunks.join("");
    assert.ok(!blob.includes(SECRET));
    assert.ok(blob.includes(PROJECT));
  } finally {
    if (prevAgentDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR = prevAgentDir;
  }
});

function shellImportDeps(over = {}) {
  const fakeEntry = pathToFileURL(path.join("/fake", "pkg", "dist", "index.js")).href;
  return {
    resolvePiPackageEntry: () => fakeEntry,
    importShellModule: async (url) => {
      over.shellUrl = url;
      return {
        killTrackedDetachedChildren: () => {
          over.killed = true;
        },
      };
    },
  };
}

test("execute: finally kills detached children via dist/utils/shell.js", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const track = {};
  const { pi } = stubPi();
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
    ...shellImportDeps(track),
  });
  assert.ok(track.shellUrl);
  assert.ok(track.shellUrl.endsWith("/dist/utils/shell.js"));
  assert.ok(!track.shellUrl.includes("/dist/dist/"));
  assert.ok(track.killed);
});

test("execute: finally kills detached children after thrown prompt", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const track = {};
  const { pi } = stubPi({ promptReject: new Error("prompt boom") });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
    ...shellImportDeps(track),
  });
  assert.ok(track.killed);
});

test("execute: resource loader failure removes nw-pi-agent temp dir", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const track = {};
  const { pi, over } = stubPi();
  pi.DefaultResourceLoader = class {
    constructor(opts) {
      over.loaderOpts = opts;
      track.agentDir = opts.agentDir;
    }
    async reload() {
      throw new Error("reload failed");
    }
  };
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create(),
    ...shellImportDeps(track),
  });
  assert.ok(track.agentDir);
  assert.equal(fs.existsSync(track.agentDir), false);
  assert.ok(track.killed);
});

test("execute: stream write uses post-refresh OAuth token from getAuth", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const INITIAL = "oauth-access-initial-abc";
  const REFRESHED = "oauth-access-refreshed-xyz";
  let getAuthCalls = 0;
  const runtime = {
    getModel: () => ({ cost: { input: 1 } }),
    checkAuth: async () => ({ type: "oauth" }),
    getAuth: async () => {
      getAuthCalls += 1;
      const token = getAuthCalls === 1 ? INITIAL : REFRESHED;
      return { auth: { accessToken: token } };
    },
  };
  const asstEv = {
    type: "message_end",
    message: {
      role: "assistant",
      content: [{ type: "text", text: `tool dumped ${REFRESHED}` }],
    },
  };
  const { pi } = stubPi({ events: [asstEv] });
  await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: runtime,
  });
  const blob = out.chunks.join("");
  assert.ok(getAuthCalls >= 2);
  assert.ok(!blob.includes(REFRESHED));
  assert.ok(!blob.includes(INITIAL));
  assert.ok(blob.includes("[redacted]"));
});

test("execute: finally removes only new pi-bash overflow logs from private TMPDIR", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  const hostTmp = fs.mkdtempSync(path.join(os.tmpdir(), "nw-pi-host-"));
  const outside = path.join(hostTmp, `pi-bash-outside-${process.pid}.log`);
  fs.writeFileSync(outside, "leave me\n");
  const privateTmp = fs.mkdtempSync(path.join(hostTmp, "child-"));
  const prevTmp = process.env.TMPDIR;
  process.env.TMPDIR = privateTmp;
  const preExisting = path.join(privateTmp, `pi-bash-pre-${process.pid}.log`);
  fs.writeFileSync(preExisting, "keep me\n");
  const spill = path.join(privateTmp, `pi-bash-test-${process.pid}.log`);
  assert.equal(fs.existsSync(spill), false);
  try {
    const { pi } = stubPi({
      promptHook: () => fs.writeFileSync(spill, "overflow output\n"),
    });
    await execute(runDir, {
      out: { write() {} },
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: await pi.ModelRuntime.create(),
    });
    assert.equal(fs.existsSync(spill), false);
    assert.equal(fs.existsSync(preExisting), true);
    assert.equal(fs.existsSync(outside), true);
  } finally {
    if (prevTmp === undefined) delete process.env.TMPDIR;
    else process.env.TMPDIR = prevTmp;
    try {
      fs.rmSync(hostTmp, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  }
});

test("execute: SIGTERM handler kills detached children and aborts", async () => {
  const execute = await loadExecute();
  const runDir = layout();
  let aborted = false;
  const track = {};
  const { pi } = stubPi({ abort: () => { aborted = true; } });
  let termHandler;
  const origOn = process.on.bind(process);
  process.on = (ev, fn) => {
    if (ev === "SIGTERM") termHandler = fn;
    return origOn(ev, fn);
  };
  try {
    await execute(runDir, {
      out: { write() {} },
      err: { write() {} },
      importPi: async () => pi,
      modelRuntime: await pi.ModelRuntime.create(),
      ...shellImportDeps(track),
    });
    assert.ok(termHandler);
    termHandler();
    assert.ok(track.killed);
    assert.ok(aborted);
  } finally {
    process.on = origOn;
  }
});

// ---- SPEC-0556: file-backed sessions ----------------------------------------------------------

function stubPiSessions(over = {}) {
  const base = stubPi(over);
  base.pi.SessionManager.create = (cwd, dir) => {
    over.createCall = { cwd, dir };
    return { getSessionFile: () => path.join(dir, "s-new.jsonl"), getHeader: () => ({ id: "h" }) };
  };
  base.pi.SessionManager.open = (file, dir, cwd) => {
    over.openCall = { file, dir, cwd };
    return { getSessionFile: () => file, getHeader: () => ({ id: "h" }) };
  };
  return base;
}

test("execute: a persisted run uses SessionManager.create in session_dir", async () => {
  const execute = await loadExecute();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-sess-"));
  const runDir = layout({ persist_session: true, session_dir: dir });
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi, over } = stubPiSessions();
  const code = await execute(runDir, { out, err: { write() {} }, importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create() });
  assert.equal(code, 0);
  assert.equal(over.createCall.dir, dir);
  assert.equal(over.createCall.cwd, worktreeCwd(runDir));
  assert.equal(over.sessionCwd, undefined);              // not in memory
  const last = chunksToLines(out.chunks).at(-1);
  assert.equal(last.session_id, path.join(dir, "s-new.jsonl"));
});

test("execute: a resumed run opens the session file and counts only its own turn", async () => {
  const execute = await loadExecute();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-sess-"));
  const file = path.join(dir, "s-old.jsonl");
  fs.writeFileSync(file, "{}\n");
  const runDir = layout({ persist_session: true, session_dir: dir, resume_session: file });
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const messages = [{ role: "assistant", stopReason: "stop",
    content: [{ type: "text", text: '{"status":"done"}' }],
    usage: { input: 900, output: 90, cost: { total: 0.5 } } }];
  const over = {
    messages,
    promptHook: () => messages.push({ role: "assistant", stopReason: "stop",
      content: [{ type: "text", text: '{"status":"done","summary":"again"}' }],
      usage: { input: 10, output: 5, cost: { total: 0.02 } } }),
  };
  const { pi } = stubPiSessions(over);
  const code = await execute(runDir, { out, err: { write() {} }, importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create() });
  assert.equal(code, 0);
  assert.deepEqual(over.openCall, { file, dir: undefined, cwd: worktreeCwd(runDir) });
  assert.equal(over.createCall, undefined);
  const last = chunksToLines(out.chunks).at(-1);
  assert.equal(last.session_id, file);
  assert.equal(last.total_cost_usd, 0.02);
  assert.equal(last.result, '{"status":"done","summary":"again"}');
});

test("execute: a resumed run whose session file is gone fails before any turn", async () => {
  const execute = await loadExecute();
  const runDir = layout({ persist_session: true, resume_session: "/nonexistent/s.jsonl" });
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi, over } = stubPiSessions();
  const code = await execute(runDir, { out, err: { write() {} }, importPi: async () => pi,
    modelRuntime: await pi.ModelRuntime.create() });
  assert.equal(code, 1);
  assert.equal(over.promptCalls, undefined);
  const last = chunksToLines(out.chunks).at(-1);
  assert.equal(last.is_error, true);
  assert.equal(last.error_code, "resume_missing");
});

// SPEC-0891: sign-in, the anthropic rule, --ask, and provider / billing / usage on the result
const OPENAI = { pi_provider: "openai", pi_id: "gpt-6.2-sol" };

async function runSignIn(layoutOver, over, onPrompt) {
  const execute = await loadExecute();
  const runDir = layout(layoutOver);
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  const { pi, session, runtime } = stubPi(over);
  let prompted = 0;
  const prompt = session.prompt.bind(session);
  session.prompt = async (text) => {
    prompted += 1;
    if (onPrompt) await onPrompt({ pi, session, over });
    return prompt(text);
  };
  const code = await execute(runDir, {
    out,
    err: { write() {} },
    importPi: async () => pi,
    modelRuntime: runtime,
  });
  return { code, prompted, last: JSON.parse(out.chunks.at(-1)), blob: out.chunks.join("") };
}

// drives the inline extension the child registers, as the SDK would
function emitResponse(over, status, headers) {
  const handlers = [];
  for (const factory of over.loaderOpts.extensionFactories) {
    factory({ on: (name, fn) => name === "after_provider_response" && handlers.push(fn) });
  }
  for (const fn of handlers) fn({ type: "after_provider_response", status, headers });
}

test("SPEC-0891 execute: a refused refresh is a sign-in fault before any prompt", async () => {
  const { pi, session, runtime } = stubPi();
  const execute = await loadExecute();
  const out = { chunks: [], write(s) { this.chunks.push(s); } };
  let prompted = false;
  session.prompt = async () => { prompted = true; };
  runtime.getAuth = async () => { throw new Error("OAuth refresh failed for openai"); };
  const code = await execute(layout(OPENAI), {
    out, err: { write() {} }, importPi: async () => pi, modelRuntime: runtime,
  });
  assert.equal(code, 1);
  assert.equal(prompted, false);
  assert.equal(JSON.parse(out.chunks.at(-1)).result, "sign in to openai again");
});

test("SPEC-0891 execute: anthropic account credentials are refused with no model request", async () => {
  for (const getAuth of [
    { source: "OAuth", auth: { apiKey: "account-token-value" } },
    { source: "ANTHROPIC_OAUTH_TOKEN", auth: { apiKey: "some-token-value" } },
    { source: "ANTHROPIC_API_KEY", auth: { apiKey: "sk-ant-oat01-zzzzzzzz" } },
    { source: "ANTHROPIC_AUTH_TOKEN", auth: { headers: { Authorization: "Bearer sk-ant-oat01-zz" } } },
  ]) {
    const r = await runSignIn({}, { getAuth });
    assert.equal(r.code, 1);
    assert.equal(r.prompted, 0);
    assert.equal(r.last.result, "anthropic in Pi needs an API key");
  }
  for (const getAuth of [
    { source: "ANTHROPIC_API_KEY", auth: { apiKey: "sk-ant-api03-zzzz" } },
    { source: "workload identity federation", auth: {} },
  ]) {
    const r = await runSignIn({}, { getAuth });
    assert.equal(r.prompted, 1);
    assert.equal(r.last.billing, "api_key");
  }
});

test("SPEC-0891 execute: usage headers reach the result, without the credential", async () => {
  const getAuth = { source: "OAuth", auth: { apiKey: SENTINEL } };
  const sent = await runSignIn(OPENAI, { getAuth }, ({ over }) =>
    emitResponse(over, 200, {
      "X-Codex-Primary-Used-Percent": "12.5",
      "x-codex-primary-reset-at": "1900000000",
      "x-codex-secondary-used-percent": "40",
      "x-codex-secondary-reset-at": "1900003600",
      "x-codex-plan-type": "plus",
    }));
  assert.deepEqual(
    [sent.last.provider, sent.last.billing, sent.last.plan, sent.last.plan_usage],
    ["openai", "account", "plus", {
      primary_pct: 12.5, primary_reset: 1900000000,
      secondary_pct: 40, secondary_reset: 1900003600,
    }],
  );
  assert.ok(!sent.blob.includes(SENTINEL));
  const none = await runSignIn(OPENAI, { getAuth }, ({ over }) =>
    emitResponse(over, 200, { "x-codex-turn-state": "x" }));
  assert.equal(none.last.plan, null);
  assert.equal(none.last.plan_usage, null);
});

test("SPEC-0891 execute: a refused model and a 401 during a run are named faults", async () => {
  const failWith = (message, status) => async ({ over }) => {
    if (status) emitResponse(over, status, {});
    throw new Error(message);
  };
  const refused = await runSignIn(OPENAI, {}, failWith("400 model_not_in_accessible_catalog"));
  assert.equal(refused.last.result, "model openai/gpt-6.2-sol refused by the account");
  assert.equal(refused.last.provider, "openai");
  const signin = await runSignIn(OPENAI, {}, failWith("request failed", 401));
  assert.equal(signin.last.result, "sign in to openai again");
  const other = await runSignIn(OPENAI, {}, failWith("socket hang up"));
  assert.equal(other.last.result, "socket hang up");
});

test("SPEC-0891 --probe: a refused refresh names the sign-in", async () => {
  const { probeProviders } = await import(PI_EXEC);
  const runtime = { getAuth: async () => { throw new Error("refresh refused"); } };
  const rec = await probeProviders(["openai"], {
    importPi: async () => ({ ModelRuntime: { create: async () => runtime } }),
  });
  assert.deepEqual(rec, { ok: false, missing: ["openai"], error: "sign in to openai again" });
});

test("SPEC-0891 --ask: one result per model, no tools and no project content", async () => {
  const { askModels } = await import(PI_EXEC);
  const seen = [];
  const replies = {
    ok: { stopReason: "stop" },
    no: { stopReason: "error", errorMessage: "model_not_in_accessible_catalog" },
    auth: { stopReason: "error", errorMessage: "401 Unauthorized" },
    busy: { stopReason: "error", errorMessage: "429 rate limit" },
  };
  const runtime = {
    getModel: (p, id) => (id === "gone" ? null : { provider: p, id }),
    getAuth: async (p) => {
      if (p === "dead") throw new Error("refresh refused");
      if (p === "anthropic") return { source: "OAuth", auth: {} };
      return { source: "OAuth", auth: { apiKey: SENTINEL } };
    },
    completeSimple: async (model, context) => {
      seen.push({ model, context });
      if (model.id === "slow") throw new Error("The operation timed out");
      return replies[model.id];
    },
  };
  const got = await askModels(
    ["openai/ok", "openai/no", "openai/auth", "openai/busy", "openai/slow", "openai/gone",
      "dead/ok", "anthropic/ok"],
    { importPi: async () => ({}), modelRuntime: runtime },
  );
  assert.deepEqual(got, {
    "openai/ok": "answered", "openai/no": "refused", "openai/auth": "signin",
    "openai/busy": "unknown", "openai/slow": "unknown", "openai/gone": "unknown",
    "dead/ok": "signin", "anthropic/ok": "unknown",
  });
  assert.ok(seen.every((s) => s.model.provider === "openai"));
  assert.deepEqual(Object.keys(seen[0].context), ["messages"]);
  assert.ok(!JSON.stringify(got).includes(SENTINEL));
});

// ---- SPEC-0899: the provider_limits lines ------------------------------------------------------

/* runs `execute` with fake extension events fired during the prompt */
async function runLimits(events, { out, sdk } = {}) {
  const execute = await loadExecute();
  const runDir = layout();
  const sink = out ?? { chunks: [], write(s) { this.chunks.push(s); } };
  const handlers = {};
  const over = { ...sdk };
  const stub = stubPi(over);
  stub.over.promptHook = () => {
    for (const factory of stub.over.loaderOpts.extensionFactories) {
      factory({ on: (name, fn) => { handlers[name] = fn; } });
    }
    for (const [name, event] of events) {
      assert.equal(handlers[name](event), undefined);
    }
  };
  const code = await execute(runDir, {
    out: sink,
    err: { write() {} },
    importPi: async () => stub.pi,
    modelRuntime: await stub.pi.ModelRuntime.create(),
  });
  const lines = sink.chunks ? chunksToLines(sink.chunks) : [];
  return { code, lines, limits: lines.filter((l) => l.type === "provider_limits"), over: stub.over };
}

const response = (headers) => ["after_provider_response", { status: 200, headers }];
const streamed = (data) => ["provider_stream_event", { data }];

test("limits: only the allowed headers are written, unchanged ones once", async () => {
  const headers = {
    "Anthropic-RateLimit-Unified-5h-Utilization": "0.4",
    "x-codex-primary-used-percent": "3",
    "x-ratelimit-remaining-requests": "9",
    "retry-after": "7",
    "set-cookie": "session=abc",
    authorization: "Bearer zzz",
    "x-request-id": "r1",
    "x-retry-after-not": "1",
    "x-codex-turn-state": "opaque-session-token",
  };
  const changed = { ...headers, "retry-after": "8" };
  const { code, limits, over } = await runLimits([
    response(headers), response(headers), response({ "content-type": "a" }), response(changed),
  ]);
  assert.equal(code, 0);
  assert.equal(over.loaderOpts.noExtensions, true);
  assert.equal(limits.length, 2);
  assert.equal(limits[0].backend, "pi");
  assert.ok(Date.parse(limits[0].written_at));
  assert.deepEqual(limits[0].headers, {
    "anthropic-ratelimit-unified-5h-utilization": "0.4",
    "x-codex-primary-used-percent": "3",
    "x-ratelimit-remaining-requests": "9",
    "retry-after": "7",
  });
  assert.equal(limits[1].headers["retry-after"], "8");
});

test("limits: a codex.rate_limits event writes its rate_limits only, once", async () => {
  const rate = { primary: { used_percent: 12, window_minutes: 300 } };
  const data = { type: "codex.rate_limits", rate_limits: rate, plan_type: "plus" };
  const { limits, lines } = await runLimits([
    streamed({ type: "response.created" }), streamed(data), streamed(data),
    streamed({ type: "codex.rate_limits" }), streamed(null),
  ]);
  assert.equal(limits.length, 1);
  assert.deepEqual(limits[0].event, rate);
  assert.equal(limits[0].headers, undefined);
  assert.equal(lines.at(-1).type, "result");
});

test("limits: no events, no line", async () => {
  const { code, limits } = await runLimits([]);
  assert.equal(code, 0);
  assert.equal(limits.length, 0);
});

test("limits: a secret inside an allowed header or the event is redacted", async () => {
  const { limits } = await runLimits([
    response({ "x-codex-note": `k=${SENTINEL}` }),
    streamed({ type: "codex.rate_limits", rate_limits: { note: SENTINEL } }),
  ]);
  assert.equal(limits[0].headers["x-codex-note"], "k=[redacted]");
  assert.equal(limits[1].event.note, "[redacted]");
});

test("limits: a failing write leaves the run's result as it was", async () => {
  const out = {
    chunks: [],
    write(s) {
      if (s.includes("provider_limits")) throw new Error("disk full");
      this.chunks.push(s);
    },
  };
  const { code, lines, limits } = await runLimits([response({ "retry-after": "1" })], { out });
  assert.equal(code, 0);
  assert.equal(limits.length, 0);
  assert.equal(lines.at(-1).subtype, "success");
});
