---
id: SPEC-0631
title: A request to hold a campaign always wins, and a human's resume note never goes unread
status: proposed
owner: user
created: 2026-12-22
kind: feature
source_idea: IDEA-1569
tags: [agentic, conductor, queue]
depends_on: [SPEC-0232, SPEC-0302, SPEC-0540, SPEC-0629]
---

## Context

The independent review of SPEC-0540 found three ways a person's request is silently overridden.
All references are to `src/nightwright/agentic/`.

1. **A hold is overridden by an automatic resume.** `nw queue park` during `CLOSING`, followed by
   a `base_moving` close result, parks with the step's own reason. SPEC-0540 records the request
   as `park.park_request`, but `queue._park` still schedules `park.auto`, and 60 s later the
   campaign is back in `CLOSING` and can merge. Other queue paths that leave `PARKED`
   (`config_recovered`, the cost-cap policy, `restart._resume`) ignore the request too.
   Separately, `_park_row` and the tick's admission and slot transitions write the campaign from
   a snapshot read earlier, so a request written in between is overwritten (found by reading).
2. **A note goes unread.** `apply_resume` puts a note in `pending_brief.human_notes`. After a
   resume to `REVIEWING`, the same minors park the campaign again and a conformance waive sends it
   to `CLOSING` with the note still there; a review that passes does the same. The conductor's
   resume notes land in the same list with no author.
3. **Holds are invisible and partly honoured.** Escalating a held park re-parks it as
   `human_decision` without the request, so a withdrawal loses it. A conductor's
   `nw queue resume` does not look for a hold. CLI, TUI and dashboard park views do not show it.

## Goals / Non-goals

**Goals**
- A park made from, or during, a request to hold is never left by an automatic resume.
- The hold survives re-parks and escalations; other agents' resumes refuse and name who asked.
- A human's resume note is delivered to a persona that acts on it before the campaign closes.
- Park views say who asked for the hold and why.

**Non-goals**
- A new command to hold an already parked campaign (`plan_park` still refuses `PARKED`; only the
  race in Design §3 attaches a hold to a park).
- Refusing an agent's `abandon` of a held campaign.
- Making reviewers prove they acted on a note; only implementer and spec-writer runs count.

## Decision

1. **A hold is `park.park_request`.** Every park that results from a request to park carries
   `{reason, detail, at, by}`, and it stays on the campaign until a resume or abandon.
2. **Who may release it.** A human always. An agent may release a hold it placed itself, or one
   the queue placed (`by: queue`, SPEC-0420 red-base rules). Every other agent is refused and told
   who asked and why. The queue never resumes a held park by itself, whoever placed the hold.
3. **A human's note is read before close.** Resume notes are recorded with their author. While a
   human's note is unread, waivers refuse, and a campaign that reaches `CLOSING` goes to
   `IMPLEMENTING` with the note instead of closing. Agents' notes block nothing.

Letting an agent release its own hold reads "agents' resumes refuse while it stands" as "may not
override somebody else's hold": otherwise every conductor park would need the human to undo it.

## Design

### 1. One rule in `_park`

`queue.hold_of(state) -> dict | None` returns `park.park_request` when `PARKED`, else the request
in `park_requested`. A `human_decision` request is not itself a hold (the open escalation already
guards it); its `replaces` entry, when present, is.

`queue._park` computes the hold from `state["park_requested"]` (through the rule above) and, when
the campaign is already `PARKED`, from the existing `park.park_request`. When both exist, a
human's wins. It writes `park.park_request` and, when held, never sets `park.auto`. This covers
the deferred park, the step-parked-itself paths in `_apply` (which drop their own `extra`
copying), `_park_row`, the `apply_error` park and the escalation re-park. `apply_park`'s immediate
park passes its own request as `park_request`.

`apply_park` never lets an agent's request replace a human's pending `park_requested`; it records
the second request as a ledger `note` only.

### 2. Releasing

`plan_resume` and `apply_resume` (the latter under the item lock) call one check: with a hold and
`by` neither `human` nor the hold's `by`, and the hold's `by` not `queue`, raise `ValueError`:
`<campaign>: <who> asked to hold it (<at>): <detail>; only <who> or a human can resume it`.
`by == "queue"` is refused for any hold. `apply_resume` clears the park and so releases the hold.

The other exits from `PARKED` skip a held park and leave it unchanged: the `config_recovered` loop
in the tick, `_cost_policy_parked` (no resume, no decision record) and `restart._resume`.
`_auto_resume_step` gives up (`_auto_give_up`, error `the park holds a request`) on a park that has
both `auto` and a hold, which state written before this change can have.
`_waive_classification` keeps refusing any held park, as SPEC-0540 does.

### 3. The races

- `_park_row` and the tick's listing-snapshot transitions (`slot_free`, `admitted`,
  `red_main_admitted`, `config_recovered`) re-read the campaign under its item lock. When `state`
  or `park_requested` differs from the snapshot, they write nothing; the next tick decides.
  Read and write happen under the same lock hold.
- When `apply_park` finds the campaign `PARKED` although its plan saw it live, it no longer
  raises: it attaches the request as `park.park_request` (human precedence as above), removes
  `park.auto`, appends a `note` and returns the state.

### 4. Escalations

Because `_park` preserves the hold, escalating a held park keeps `park_request`, and withdrawing
the escalation leaves it standing. A deferred escalation's `replaces` request becomes the hold
when it parks. An answered escalation does not release a hold; the human resumes.

### 5. Notes

`state["resume_notes"]` is a list of `{text, by, at}`, appended by `apply_resume` for every note;
`text` is the exact string added to `pending_brief.human_notes`. Add `resume_notes` to the keys
`_apply` copies onto the fresh state.

`plan_resume` gains `context: str | None`, generated text placed before `note` in the brief. The
dashboard passes its "parked on" text as `context` and only the typed text as `note`. With no
typed note, the entry is recorded with `by: queue`, so it blocks nothing. The
`spec_review_unavailable` target choice keeps looking at whether there is any note or context.

`unread_human_notes(state)` returns the `by: human` entries of `resume_notes`, plus every
`pending_brief.human_notes` string with no entry (written before this change, author unknown, so
treated as a human's).

An entry is read, and removed, when an implement or spec-write result is applied and its `text`
is in the `human_notes` of the brief that run had. Do this in one helper used where `_apply`
drops the brief for those runs. A brief rebuilt without the note leaves the entry unread.

**Waivers.** `_waive_classification` refuses both targets (`IMPLEMENTING` and the conformance
ones) with `a human note is waiting: …` when `unread_human_notes` is non-empty. This replaces
SPEC-0540's "any note" check, so a conductor's own note no longer blocks a spec-review waive.

**Close.** Every dispatch of a `CLOSING` campaign (close or conflict-resolve step, whatever led
there) first checks `unread_human_notes`. When non-empty:
- a campaign with an implement step moves to `IMPLEMENTING` through `_enter_slot_or_wait`
  (reason `human_note_unread`), with a `pending_brief` of `source: human` holding the unread
  texts. It does not count as a fix loop. Gates and review then run as after any implement.
- a `merge`, `revert` or split campaign parks `human`, `resume_to: CLOSING`, with the notes in the
  detail and as a `by: human` `park_request`. The notes are marked read at that park, so the
  human's next resume can close.

### 6. Views

One formatter, `held by <by> (<at>): <detail>`, used by:
- `nw queue` list and show (`cli_queue.py`), including the parked tables with a detail column; a
  pending request shows as `park requested by <by>: <detail>`;
- the TUI campaign detail (`tui/agentic_model.py`) and overview "why parked" line
  (`tui/campaign_overview.py`);
- the dashboard handover block (`dashboard/parked.py`); with a human's hold, `waits_on` is `you`.

A parked row's `owner` is `human` when the hold is a human's.

On the dashboard, a typed note for a resume not targeting `IMPLEMENTING` reads "Your note goes to
the implementer before the campaign can close." For a campaign with no implement step it reads
"The campaign stops again with your note before it closes."

`skills/nw-conduct` gains a row: a held park is left alone; tell the human who asked and why.

## Alternatives considered

- **Only the human may release any hold** — conductor parks would all become human work.
- **Park with a new `unread_note` reason instead of implementing** — stops work and asks the human
  to repeat what the note already says.
- **Change `human_notes` entries to objects** — every brief builder and renderer copies that list;
  a separate record also survives a rebuilt brief.
- **Count a passing review as reading the note** — a pass does not show the note was acted on.

## Acceptance criteria

- [ ] A park requested during `CLOSING` followed by a `base_moving` result parks with
      `park_request`, has no `auto`, and is still `PARKED` after ticks past the resume delay.
- [ ] `config_recovered`, the cost-cap policy, `restart` resume and `_auto_resume_step` (with
      pre-existing `auto`) each leave a held park `PARKED`.
- [ ] A request written between the tick's listing read and its park, admission or slot write is
      still honoured; `apply_park` on a campaign that parked after planning attaches the hold.
- [ ] A conductor's or steward's resume of another's hold fails at plan and at apply, naming who
      asked and why; a human's succeeds; an agent can resume its own or a `queue` hold.
- [ ] An agent's park request does not replace a human's pending one.
- [ ] Escalating a held park (immediate and deferred) keeps the hold, also after withdrawal.
- [ ] With a human's unread note, a conformance waive and a spec-review waive refuse.
- [ ] With a human's unread note, a passing review leads to an implement run whose brief holds the
      note, not to a close; after that run the campaign can close.
- [ ] A conductor's note blocks neither a waive nor a close; nor does a dashboard resume with no
      typed note.
- [ ] A campaign with no implement step parks with the note and closes after a human resume.
- [ ] CLI list and show, TUI detail and overview, and the dashboard block show who asked and why.
- [ ] The dashboard's note text matches what happens for each resume target and campaign kind.

## Test plan

- **Automated tests:** new `tests/test_campaign_hold.py`, with the single module marker
  `pytestmark = pytest.mark.fast`, using the queue fixtures of `tests/test_advisory_waiver.py`:
  - hold in `CLOSING` + `base_moving`, then ticks past `resume_at` (fails today);
  - each other queue exit from `PARKED` against a held park; `auto` left over from before;
  - a request injected after the listing read, for park, admission and slot writes; the
    `apply_park` parked-meanwhile case;
  - resume permission by actor and hold owner, at plan and apply; request precedence;
  - escalate then withdraw, immediate and deferred (fails today);
  - resume `--to REVIEWING` with a note, same minors, conformance waive refuses (fails today);
    the same with a passing review reaches `IMPLEMENTING` with the note (fails today);
  - conductor note and context-only resume do not block; merge campaign park and resume;
  - a brief rebuilt without the note leaves it unread;
  - CLI output, overview line and dashboard handover text show the hold and the note wording.
- Update the existing assertions in `tests/test_advisory_waiver.py` and
  `tests/test_agentic_dashboard.py` that depend on the replaced note check or page text.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none beyond the automated cases; they drive the real tick.
- **Regression guard:** affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`) and `python3 tools/spec_lint.py`.

## Rollout / migration

No data migration. `resume_notes` and `park_request` are optional. Parks written before this
change with `park_request` and `auto` are given up by `_auto_resume_step`; unattributed notes
count as a human's. Restart the runner and dashboard to load the change.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` exits 0.

## Open questions

None.
