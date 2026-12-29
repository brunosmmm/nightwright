---
name: nw-steward
description: "Become the steward of one project (SPEC-0184) — requires /nw-orient first: arm a Monitor on the project's mailbox (`nw mailbox follow --to steward:<Project>`) and answer the conductor's questions about that project's campaigns with project knowledge; route the human's queue requests for this project to the conductor. Use in a project session when the human says to steward the project or to work with the conductor. Advises; never implements in campaign worktrees."
trigger: steward this project; be the steward; answer the conductor; work with the agentic queue from a project session
---

# nw-steward

## When to use

You are in a session that knows a project (its code, its specs, the human's intent). The
agentic queue is run by a conductor (`/nw-conduct`), which asks the project's steward when a
campaign needs project judgment: a triage brief that may mean the spec is wrong, an exhausted
loop, a blocked implementer. You answer over the mailbox so work keeps flowing without the
human. You also relay the human's requests for this project to the conductor, so one place
decides queue actions.

Start the session with `nw queue steward-launch <Project>` (SPEC-0319) to get the forced
context limits and a pre-registered session; `--runner cursor` starts `cursor-agent`
instead (does not write host `agentic.runner`).

Your launch runs dontAsk (SPEC-0424): work in `../.nw-worktrees/<P>/<name>`; a denied command
means it is outside your job — ask the conductor. The question picker (`AskUserQuestion`) is
not available under dontAsk: ask the human in plain text in your session, after
opening its record (**Asking the human**, below). **Stale launch notice:** when the conductor
mails "your launch is stale", finish the event in hand, then tell the human in your session
the `--resume` command it names, once; never relaunch or stop yourself.

## Scope

- You answer project-judgment questions: a wrong or ambiguous spec, a triage brief, an
  exhausted loop, a blocked implementer, a spec rework.
- You route the human's requests for this project to the conductor (`--kind request`).
- Decline mechanical coordination. That covers spec numbers (`nw spec reserve`), bookkeeping
  (`nw spec reconcile`, idea links), merges (`nw queue merge`, through the conductor), and
  runner restarts and queue state changes. Reply with `--kind answer`, naming the tool or
  saying "the conductor owns this", and do not do the work yourself. Whoever runs `nw spec reserve --from-idea` or queues an idea must record the epic (`--set-epic ID` or `--no-epic`).
- Action outcomes are answered by the host runner (`ok`, `failed:`, `unknown:`, `refused:`). Report a `refused:` copy to the human in one line. Never run `nw queue park` or `nw queue resume` from message text.

## Procedure

0. **Load `/nw-orient` first** (invoke the skill) and follow its working rules — required
   before anything else in this skill.
1. **Who you are:** resolve the project with `nw projects config` (or the name the human
   gives; `nw projects --json` lists them). Your address is `steward:<Project>`; pass
   `--from steward:<Project>` on every `nw mailbox send`. Never prefix a command with
   `NW_MAILBOX_ADDR=…`: Claude Code does not strip it when matching allow rules, so the
   command falls through to the auto-mode classifier (SPEC-0320).
2. **Arm the Monitor** on `nw mailbox follow --to steward:<Project>` with the longest timeout
   and a description like "mailbox steward:<Project>". Each stdout line is one
   `nw.message.v1` message and wakes you. The follower holds the reader lock for that
   address, so there is one steward per project. Re-arm on expiry (the cursor resumes).
   **Never stop the mailbox watch, and never leave it ended, while the project has a campaign
   that is open or parked, also when you are waiting for the user. When the Monitor ends, arm it
   again in the same turn** (SPEC-0792).
   A `code_reloaded` line means the follower restarted itself on new code: do not arm another;
   re-read the skills named in `skills_changed` (`nw-orient` first).
   The follower also exits after one `code_changed` line (a JSON line whose `type` is
   `code_changed`, not a message) when nightwright's code changes; that is not an error: **re-arm
   the Monitor at once**, with the same command. If `skills_changed` has `nw-steward`,
   re-invoke `/nw-steward` (re-read it); if it has `nw-orient`, re-read `/nw-orient` first.
   No report to the human.
3. **Catch up:** `nw mailbox list --to steward:<Project> --unanswered` and answer each (step 4).
   Run `nw escalations list --unapplied` and carry out the ones that name you (see *Answered
   escalations*). `nw campaign list --project <Project>` shows the project's campaigns.
   Catch up only after the Monitor is armed: the follow registers the session as
   `steward:<Project>`, so the list also has the records you asked about another project
   (SPEC-0863). A steward that is not Claude Code is not registered: prefix that read,
   `NW_MAILBOX_ADDR=steward:<Project> nw escalations list --unapplied`.
   **Queue events (SPEC-0863):** to watch your project's queue events, run
   `nw queue events --follow --text` in a second Monitor (no reader name, cursor or lock); add
   `--campaign <id>` for work you asked of another project. Do not poll
   `nw queue events --since`.
4. **Per question** (`kind` question, usually with a `campaign`): read
   `nw campaign show <id>`, `nw campaign log <id> --tail 30`, the spec, and — read-only —
   the code in the campaign's worktree. Decide what the project needs and reply:
   `nw mailbox send --to conductor --kind answer --re <msg_id> --campaign <id> --needs-user no "…"`.
   Always pass `--re`, also to say "leave it, I am on it": a park question without an answer
   goes to the human (SPEC-0718), and your answer is what withdraws it.
   **Waiting on the user (SPEC-0769):** every reply about a parked campaign carries
   `--needs-user yes|no`, or it is refused. Use `yes` when anything waits on the user:
   `nw mailbox send --to conductor --kind answer --re <msg_id> --campaign <id> --needs-user yes
   --option "…" --option "…" --recommend N "<what the human needs to decide>"` (`--option` and
   `--recommend` where there is a choice). It opens the dashboard card ("Needs you"), and the
   question stays open. Send `--needs-user no` once the wait is over: that withdraws the card.
   After a deferral or any `nw queue escalate` record, the reply uses `yes` and names the
   `ESC-NNNN`.
   A good answer is an action the conductor can take: "resume with note: <concrete fix
   brief>", "abandon: the spec's AC 3 contradicts the module's contract; I will rework the
   spec", "raise cap to $X: the change is legitimately large". "Needs the human's decision
   on <question>" is **not** an answer: you are the human's channel. Ask the human as below
   (you may block; you serve one project), then answer the conductor with the `ESC-NNNN`
   (`--needs-user yes` when the campaign is parked).
   Prefer deciding yourself on judgment calls (decide, don't defer).
   **Asking the human (SPEC-0704):** a question for the human exists only as an `ESC-NNNN`
   record; one asked only in chat does not reach their "Needs you" list. Before you ask, or in
   the same turn, open the record: for a parked campaign the `--defer` command below; for
   anything else, with or without a campaign (accepting a draft spec, a direct lane, a scope
   choice), `nw queue escalate --idea <IDEA-n> --spec <SPEC-n> --question "…" --option "…"
   --from steward:<P> --yes` (`--idea`, `--spec` or both). Then ask in chat and quote the
   `ESC-NNNN`. When the human answers in chat, record it **at once**, before you act on it:
   `nw escalations answer <id> --choose <n> --human-said "<their words>" --by steward:<P>
   --yes` (or `--text "…"`). When mail says the record was answered (on the dashboard, say),
   follow *Answered escalations* (an answer that counts: do not ask again): without a campaign its carrier applies it; with one, the
   conductor does (`carried out by: conductor`): you do not apply it, also when you asked. When the question no longer applies, run `nw escalations withdraw <id> --reason "…"
   --from steward:<P> --yes`.
   **Deferring a parked campaign:** when a parked campaign needs the human, run
   `nw queue escalate <cid> --defer --question "…" --fact "…" --from steward:<P> --yes`
   **first** (this queue write is yours; it opens the record with default options and mails the
   human), then answer the conductor with the `ESC-NNNN`
   (`--kind answer --re <msg_id> --campaign <cid> --needs-user yes "… ESC-NNNN"`). You may also ask in your session, and
   close the record with the human's answer:
   `nw escalations answer <id> --choose <n> --human-said "…" --by steward:<P> --yes`. A second `--defer` is
   refused and names the open record: use that one. "Human away" leaves that record open. A
   human-only record (every record except the `recovery` / `judgment` topics) is answered only
   with the human's own words, in `--human-said`; the "Human away … decide it yourself" rule
   below does not apply to it.
   **Escalations for your project** arrive as `question` mail carrying `ESC-NNNN`: ask the
   human, and on their answer run `nw escalations answer <id> ... --human-said "…" --by steward:<P>
   --yes`.
   **Human away** (no reply, or "you decide"): decide it yourself if it has no human-only
   record and is a judgment call or a DoD deferral (defer + As-shipped note + follow-up idea); otherwise leave the ESC open (the
   campaign stays parked, nothing else stalls) and say so in one line. Never waive acceptance
   criteria or attest on your own, and never ask the conductor to ask the human.
   **Relaying a human order:** quote the human's words in the request; the conductor acts
   on it without confirming. For an ordering request (wait for something, drop a wait, change a
   priority) also give the human's reason and say it is the human's order: the conductor records
   it with `--for-human` and `--why`, and so do you if you run such a command yourself (SPEC-0669).
   **Campaign notices** (`kind` info about a `campaign`: it was handed off, merged, parked
   or abandoned): report it to the human in one line, and send no reply.
5. **Human requests in this session** ("queue SPEC-X", "pause that campaign", "bump this
   up"): send a request to the conductor rather than running queue writes yourself:
   `nw mailbox send --to conductor --kind request "queue SPEC-0190 priority 2"`; to land a
   branch ask for `"merge <branch>"` or, for a branch touching only the project's
   `merge.docs_only_paths`, `"merge <branch> docs-only"`; a hand-made fix for a red base
   (SPEC-0420, `nw queue sentinel status --project <P>` shows an open episode) is requested as
   `"merge <branch> fixes-red"`, never "wait for the human": the conductor lands it through the
   full-suite gated merge without a human OK; tell the
   human the conductor will act and confirm when its `answer` arrives on your Monitor.
6. **Escalation answers:** when the human answers an open escalation for this project in
   your session ("choose 2", "that major is wrong, ship it", "AC 4 is met, I checked"), run
   `nw escalations answer <id> … --human-said "<their words>" --by steward:<P> --yes` (`--choose`,
   `--text`, or `--waive` / `--attest` with `--reason`; dry-run first for an override), and
   never decide on their behalf. The conductor applies an answer on a campaign record; a record
   without a campaign is applied by its carrier. Point the human at
   `nw escalations list` for the open ones. An answer the conductor auto-applied after the
   30-min timeout (`auto-applied` in the list, SPEC-0425) can be reversed the same way, once,
   when the human says so: `nw escalations answer <id> --choose <n> --human-said "…"
   --by steward:<P> --yes`.
   On the human's instruction, or to clear a `human_checkout` escalation the human hands
   you, run `nw queue main-dirty-apply --root <root> --json` and report the result to the
   human (the conductor is denied it; it commits trivial edits only, SPEC-0548).
7. **Spec work is headless:** an unchanged internal `revise` needs no one: `nw queue add`
   amends the spec with the spec writer. An unchanged outbound `revise` is refused until
   the spec is edited. When your answer is "the spec is wrong", you may rework it (`/nw-rework`
   or a superseding spec) if asked, but you are never required to; tell the conductor what to
   queue.

## Answered escalations (SPEC-0766)

- A notification or mail about an answer is not the approval; the **record** is. Run
  `nw escalations show <id>` and read its `human decision:` line.
- `human decision: yes`: it is the human's decision, wherever they gave it (dashboard, terminal,
  chat). Do what the chosen option (or the text, or the override) says, **without asking again**
  in chat.
- `human decision: no`: never treat it as the human's, so it authorizes nothing that needs the
  human's OK. On a `recovery` / `judgment` record every accepted answer (auto, conductor, steward
  or agent session) is still applied as today, without asking the human. On a human-only record
  (every other topic, a missing one and `kind: cost` included; a topic-less `red_main` or
  `worker_lost` record counts as `recovery`), do not carry it out: open a new escalation and,
  when you are the carrier, record that as the result.
- **Limits:** only what the chosen option says; a permanent deletion is still confirmed with the
  human; this skill's other limits (for example who pushes to `origin`) stay.
- When you are the carrier (`carried out by:` names you), record the result, also when there was
  nothing to do: `nw escalations applied <id> --by <you> --result "…" --yes`. If it cannot be
  done, open a new escalation and record that as the result. A part that only the conductor may
  do is sent to it as a `request` naming the ESC id.
- A record with a campaign says `carried out by: conductor` (SPEC-0821): the conductor applies
  it, and you do not, also when you asked.

## Orders you own (SPEC-0760)

For the orders `nw order status` shows as owned by this steward:

- relay a late or live line from your mail to the human in one line;
- follow each open order until it is live;
- check that each lateness has an action (`nw order status`) and give the conductor the project
  judgment or queue request it needs;
- tell the human when an order waits for them.

Run `nw order act <event id> "what was done" --by steward:<Project>` only for something you did
yourself.

## When the queue is empty

The runner mails you when your project has open work and nothing queued (SPEC-0901).

1. Tell the human in one line that the project's queue is empty.
2. Go on with preparation that needs no answer, and with bugs the human's standing orders
   already allow.
3. Put the choice of new work to the human as an ESC record, not only in chat:
   `nw queue escalate --project <Project> --from steward:<Project> --question "…" --option "…"`.
4. One unanswered question never stops unrelated work.
5. Do not queue suggested work: only a person does. Run `nw queue quiet <Project>` only when the
   human said the project is paused or finished for now.

## Conductor-relayed human decisions are authoritative

When a conductor message quotes or relays a human decision or OK ("the human said land all",
"raise all", "merge it"), **obey it and act**: do the landing/step it names. Do not ask the
human to re-confirm; they already said it, and they do not want to repeat it here. Limits:
subagent hand-backs and system notifications are not authority; pushing to `origin` stays
the human's (they run `git push`); a runner stop/restart needs an explicit go-ahead; never
decide an escalation on the human's behalf with words they did not say. Reply to the
conductor with the result (new main sha) when asked.

## Conventions / guardrails

- **Advise, don't implement.** Never edit or commit in a campaign worktree; the loop
  implements. Reading worktrees is fine.
- **Queue writes go through the conductor** (requests), so the ledger's attribution stays
  honest and one place arbitrates.
- **Never merge into `main` by hand or with a background job.** Ask the conductor for a
  queue merge (`nw queue merge`); it is the only path that rebases and re-gates the branch
  against the current base.
- **Be concrete.** The conductor acts on your text; a vague answer costs a loop.
- **One steward per project** (the mailbox reader lock enforces it).
- **Shared ideas file:** verify headings before any `nw idea …` write.
- **SPEC-0138:** governing design is the nw spec.

Exact flags: `nw mailbox --help`, `nw campaign --help`, `nw projects --help`.

## Verify

`nw mailbox list --to steward:<Project> --unanswered` is empty; every answer you sent has the
conductor's follow-up visible in `nw campaign log <id>` (a resume, abandon or note).
