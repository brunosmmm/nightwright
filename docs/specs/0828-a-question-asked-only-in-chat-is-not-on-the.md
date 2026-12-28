---
id: SPEC-0828
title: "A question asked only in chat is caught when the turn ends, and a changed skill is announced to sessions that loaded it"
short_title: "Catch questions asked only in chat"
status: proposed
owner: user
kind: feature
created: 2026-12-28
source_idea: IDEA-2018
parent: none
depends_on: [SPEC-0704]
tags: [agentic, escalations, hooks, skills]
---

## Context

On 2026-12-28 a session asked the human two questions. Only the one filed as ESC-0110 was on the
dashboard; the other stood only in chat.

The rule exists since [SPEC-0704](./0704-everything-assigned-to-the-human-appears-under-needs-you.md):
`skills/nw-orient/SKILL.md` says that a question that is not an `ESC-NNNN` record does not exist.
It is only text. Nothing checks it, and a session that loaded `nw-orient` before the rule was added
never sees it.

What exists and is reused:

- `nw skills install` merges nightwright's Claude Code hooks into the user settings
  (`src/nightwright/agent_permissions.py`, `sync`).
- `nw-conductor-git-guard` (`src/nightwright/agentic/git_guard.py`) is a light console script run
  by a hook: few imports, fails open, decides through JSON on stdout.
- `nw escalations answer … --human-said "…"` closes a record with an answer the human gave in chat.

## Goals / Non-goals

**Goals**
- A Claude Code session that talks to the human and ends its turn asking for a decision it has not
  filed is told once to file it, before the turn ends.
- The check uses no model, takes under a second, fails open and never loops.
- The conductor, queue agents and sub-agents never hear from it.
- A session that loaded a skill whose text then changed is told so on its next `nw` command.

**Non-goals**
- Understanding the message. The check is a fixed set of text rules; it can miss a question and it
  can flag one that asks for nothing.
- Questions asked through the `AskUserQuestion` tool, which do not end the turn.
- Closing a record automatically from what the human types.
- Any change to the dashboard.
- Announcing changes of skills that `nw` does not install, or of a skill's supporting files.

## Decision

Install a `Stop` hook, `nw-question-guard`. It reads the session's last message, finds requests for
a decision by fixed text rules, and compares them with the open escalation records. When one is not
covered, it blocks the end of the turn once, with a reason that says how to file it with
`nw queue escalate`, or to say that it is no decision.

Install a second small hook, `nw-skill-loaded`, that notes which `nw-*` skill text a session
loaded. The next `nw` command of that session prints one line when such a text has changed since.

```nw-picture
part: Questions
pictures:
  - type: design change
    title: A Claude chat is told once to file a question it asked only in chat
    inside: system
    parts:
      - {name: "Claude, Cursor or Pi", says: "Your chat session; Cursor and Pi are not checked"}
      - {name: Chat question check, mark: new, says: "Stops the turn's end once if a question is not filed", file: chat_question_guard.py}
      - {name: Questions, mark: changed, says: "Records which chat session filed each question", file: escalations.py}
      - {name: Skill load recorder, mark: new, says: "Notes which skill text a session loaded", file: skill_loads.py}
      - {name: Command line and terminal app, mark: changed, says: "Says when a loaded skill's text has changed", file: cli.py}
    links:
      - ["Claude, Cursor or Pi", Chat question check, ends a turn]
      - [Chat question check, Questions, reads open ones]
      - ["Claude, Cursor or Pi", Skill load recorder, loads a skill]
      - ["Claude, Cursor or Pi", Command line and terminal app, runs nw]
      - [Command line and terminal app, Skill load recorder, reads its notes]
```

## Design

### 1. Finding a request for a decision

New module `src/nightwright/agentic/chat_question.py`, pure functions, standard library only.

**Text prepared.** Fenced code, inline code, quoted lines (`>`), table rows and headings are
ignored. The rest is split into blocks (a paragraph or a list item) and sentences. Matching ignores
case.

**A sentence is a request** when one of these holds, wherever it stands in the message:

- it ends with `?` and contains `should i`, `should we`, `shall i`, `shall we`, `do you want`,
  `would you like`, `want me to`, `do you prefer`, `would you prefer`, `can i`, `may i`, `ok to`,
  `okay to`, or `which` together with `you` or `should`;
- it contains `let me know which`, `let me know whether`, `let me know if you want`,
  `tell me which`, `tell me whether`, `your call`, `up to you`, `i need your`, `please confirm`,
  `please decide`, `please choose`, `waiting for your` or `waiting on your`.

Any other sentence that ends with `?` is a request only when it is the last sentence of the message.

**Not a request (rhetorical or courtesy):**

- a question that starts with `why` or `how come`;
- a question followed in the same block by a sentence that starts with `because`, `no,`, `yes,`,
  `it turns out` or `the answer`;
- a sentence with `anything else`, `any questions`, `any other questions`, `make sense`,
  `let me know if you have` or `let me know if there is`.

An offer such as "Want me to commit this?" counts: it asks the human to decide, and dismissing it
costs one short turn.

### 2. When a request is already on the dashboard

The guard reads the records in `<data_dir>/agentic/escalations/`, open ones only. A request is
covered when:

- its block names the id of an open record (`ESC-NNNN`); or
- at least half of its content words (four letters or more, a fixed stop list removed) stand in the
  question and options of an open record that this session filed.

One record covers at most one request, and ids are matched first. A session that filed one of its
two questions is therefore still told about the other.

To know which records a session filed, `apply_escalate` and `_join`
(`src/nightwright/agentic/escalations.py`) add `$CLAUDE_CODE_SESSION_ID`, when set, to a new
optional list `sessions` on the record. A call that returns an existing record adds it too. Old
records have no list and need no migration.

### 3. The guard

New module `src/nightwright/agentic/chat_question_guard.py`, console script `nw-question-guard`
(`pyproject.toml`), written like `git_guard.py`. It reads the `Stop` payload on stdin and returns
silently with exit 0 at the first of these, in this order:

1. The payload is not a readable `Stop` object, `stop_hook_active` is true, or it has an `agent_id`.
2. The environment marks an agent run: `NW_PERSONA`, `NW_PERSONA_RUN=1`, `NW_CAMPAIGN` or
   `NW_RUN_ID` is set, or `CLAUDE_CODE_ENTRYPOINT` starts with `sdk` (headless `claude -p` and the
   Agent SDK).
3. `NW_MAILBOX_ADDR` is `conductor`, or the session is registered as the conductor.
4. No request is found (section 1).
5. The payload's `cwd` belongs to no registered project. A linked worktree counts as its
   repository's main working tree. Only from here on is the config loaded.
6. Every request is covered (section 2), or this session was already told about it.

The message is the payload's `last_assistant_message`. Without it, the guard takes the text of the
last assistant entry that is not a sidechain from the last 256 KB of `transcript_path`.

Otherwise it prints `{"decision": "block", "reason": …}`. The reason holds at most three uncovered
sentences (200 characters each) and says:

- file each with `nw queue escalate --from <$NW_MAILBOX_ADDR, else steward:<P>> --question "…"`,
  adding `--idea` or `--spec` when it has one, or `nw queue escalate <campaign> --defer` for a
  parked campaign;
- if it is already filed, name its `ESC-NNNN` next to the question; if it is no decision, say so;
- when the human answers in chat, close it with
  `nw escalations answer <id> --text "…" --human-said "<the human's words>"`.

**Once, no loop.** `stop_hook_active` stops a second block in the same turn. A hash of each
flagged sentence is kept in `<data_dir>/agentic/chat_questions/<session_id>.json`, so a later turn
is not told again about the same sentence.

**Fails open, under a second.** Every exception ends in exit 0 with no output. A 0.8 s interval
timer (`SIGALRM`) ends the check the same way. The imports before step 5 are the standard library
and `nightwright.paths`.

`skills/nw-orient/SKILL.md` gets one sentence at the SPEC-0704 rule: a hook checks it at the end of
a turn, and a session outside a steward files with `--from steward:<P>`.

### 4. A changed skill

New module `src/nightwright/agentic/skill_loads.py`, console script `nw-skill-loaded`, light and
always exit 0 with no output.

- It runs on `PreToolUse` with matcher `Skill` (`tool_input.skill`) and on `UserPromptSubmit` (a
  `prompt` that starts with `/nw-…`). A payload with `agent_id` is ignored.
- For a name that starts with `nw-` and has an installed `~/.claude/skills/<name>/SKILL.md`, it
  writes the file's SHA-256 under that name into `<data_dir>/agentic/skill_loads/<session_id>.json`.
  Loading the skill again overwrites the hash.
- The `cli` group callback (`src/nightwright/cli.py`) calls `skill_loads.notice`. When
  `CLAUDE_CODE_SESSION_ID` has such a file and hashes differ, it prints one line on stderr naming
  all changed skills, for example
  `nw: the nw-orient skill changed since this session loaded it; load it again`, and stores the new
  hashes, so each change is told once. stdout (`--json` included) is unchanged.
- It stays silent, and stores nothing, for the hook command `nw queue conductor-guard` and for
  long-running follow commands (`--follow`, `mailbox follow`), whose stderr the agent does not read.
  An error in the check never fails the command.

A sub-agent shares its session's id, so its `nw` command can be the one that prints the line. That
is accepted.

### 5. Installation

`agent_permissions.sync` adds, next to its two hooks and only when the command is not there yet:

| Event | Matcher | Command |
|---|---|---|
| `Stop` | none | `nw-question-guard \|\| true` |
| `PreToolUse` | `Skill` | `nw-skill-loaded \|\| true` |
| `UserPromptSubmit` | none | `nw-skill-loaded \|\| true` |

`_load` checks that each of the three event keys is a list, and `_has_hook` looks under the given
event. `sync` reports the new hooks, `nw skills install` prints them, and `nw skills list` counts
them as missing until installed. Other entries stay as they are, and `--dest` without `--settings`
still writes no settings.

Map: `questions.yaml` gets `src/nightwright/agentic/chat_question*.py` under `owns`, and
`command-line.yaml` gets `src/nightwright/agentic/skill_loads.py`. No part is added and no `does`
changes.

## Alternatives considered

- **A model judges the message.** The idea rules it out: it costs money and time on every turn.
- **Any open record of the session silences the check.** It would have missed the failure this spec
  comes from, one question filed and one not.
- **Scan the transcript on each `nw` command for loaded skills.** Transcripts grow large, and the
  hook knows the load when it happens.
- **More text in the skill.** A session that already loaded the skill does not read it.

## Acceptance criteria

- [ ] The recorded clear question blocks the turn's end with `decision: block`, and the reason
      quotes the question and names `nw queue escalate` and the "no decision" way out.
- [ ] The recorded rhetorical question, the recorded ending with no question and a courtesy closer
      produce no output.
- [ ] A recorded question covered by an open record (by its id, and by word overlap with a record
      this session filed) produces no output; a closed record covers nothing.
- [ ] With two questions of which one is filed, only the unfiled one is quoted.
- [ ] No output when `stop_hook_active` is true, when the same sentence was already flagged in this
      session, for the conductor (address or registry), for each agent-run marker of step 2, for a
      payload with `agent_id` and for a `cwd` outside every registered project; a linked worktree of
      a project counts as that project.
- [ ] Without `last_assistant_message` the text comes from `transcript_path`.
- [ ] Unreadable input, an unreadable store and a lookup that hangs all end in exit 0 with no
      output; the hanging lookup ends through the timer.
- [ ] A message with no request is judged without importing `click`, `yaml`, `rich` or the config.
- [ ] A record filed or joined from a session holds its id in `sessions`; answering it with
      `--human-said` from that session closes it.
- [ ] After a recorded skill file changes, the session's next `nw` command prints exactly one stderr
      line naming the skill, and the one after prints none; another session, an unchanged skill, a
      sub-agent load and `queue conductor-guard` produce no line, and stdout is unchanged.
- [ ] `nw skills install` adds the three hook entries once, keeps existing entries, and
      `nw skills list` reports them missing before and present after.
- [ ] `skills/nw-orient/SKILL.md` says the rule is checked at the end of a turn and which `--from`
      a session outside a steward uses.
- [ ] (post-merge) In a real interactive Claude Code session of a registered project, a turn that
      ends with an unfiled question is blocked once, and a session that loaded `nw-orient` is told
      after the file changes. Check: after `nw skills install`, search the session transcripts for
      the guard's reason and for the skill line; note that the check finished within its timer with
      the real config, or record `failed` with what was seen.

## Test plan

- **Fixtures:** `tests/fixtures/chat_endings/*.json`, `Stop` payloads in the shape Claude Code sends:
  `clear.json`, `rhetorical.json`, `on_dashboard.json`, `no_question.json`, and `two_questions.json`
  (the 2026-12-28 case, one question filed).
- **Automated tests**, all with temporary config, data and settings paths:
  - `tests/test_chat_question.py` (new, `pytestmark = pytest.mark.fast`): the text rules, coverage,
    every quiet case, the once-only state, transcript fallback, fail-open and timer paths, the
    import check in a subprocess, and `sessions` on filed, joined and answered records.
  - `tests/test_skill_loads.py` (new, `pytestmark = pytest.mark.fast`): recording from both payload
    kinds, the one-line notice through the CLI, and the silent cases.
  - `tests/test_agent_permissions.py` and `tests/test_skills.py` (extended): the three hook entries,
    idempotence and the listing.
  - `tests/test_no_settings_writes.py` (run): still passes.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the existing hook tests in `tests/test_agent_permissions.py` and
  `tests/test_agentic_conductor_guard.py` pass; the project's gates pass.
- **Manual verification:** none before merge; the post-merge criterion covers the real binary.

## Rollout / migration

After merge, run `nw skills install` once, with the two new console scripts on the `PATH` Claude
Code uses for hooks. New sessions pick the hooks up. A session that loaded a skill before the hooks
were installed has no note of it and is not told about its changes.

## Split remainders

- Check chat questions and announce changed skills in Cursor and Pi sessions — nw installs hooks only for Claude Code, so these sessions are not checked (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
