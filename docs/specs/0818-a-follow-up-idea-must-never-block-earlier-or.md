---
id: SPEC-0818
title: "A follow-up idea never blocks earlier or planned work"
short_title: "Follow-ups never block work"
status: accepted
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1987
parent: SPEC-0651
kind: feature
tags: [agentic, queue, scheduling]
---

## Context

The human's rule (2026-12-27): work must not be blocked because of a follow-up idea.

SPEC-0791 closed with post-merge check AC8 open, tracked by IDEA-1912. The spec of SPEC-0793 /
IDEA-1910 said in prose to start only after that check passed. Its campaign blocked twice, parked,
and then got a formal wait on IDEA-1912, which nothing runs. It stayed parked for 7 h 38 min until
the human overruled it.

Three things allowed it:

- `resolve_after` (`src/nightwright/agentic/queue.py`), used by `plan_add`, `plan_add_idea` and
  `plan_after`, accepts a wait on any idea.
- A wait on an idea with no campaign never ends by itself.
- A spec may make its start or a criterion depend on another spec's open post-merge check, and
  spec review accepts it.

Also, `nw spec postmerge --failed` only writes the line: no bug is filed.

```nw-picture
part: Queue
picture: none
```

## Goals / Non-goals

**Goals**
- No campaign is held by an automatic follow-up idea unless the human ordered that wait.
- No new spec makes work depend on another spec's open post-merge check.
- A failed post-merge check leaves a bug behind and holds nothing.

**Non-goals**
- Waiting for split-off parts (SPEC-0744): they are unbuilt scope, not follow-ups.
- Running open post-merge checks automatically.
- Limiting the number of review follow-ups.
- A spec's `depends_on`: it names specs to be built, not their post-merge checks.

## Decision

The queue refuses a new wait on an automatic follow-up idea and ignores an existing one, unless the
human ordered it. The spec writer and spec reviewer are told to refuse conditions on another spec's
open post-merge check, and `spec_lint` reports the clear cases. The conductor removes such a
condition from a blocked campaign's spec and resumes it. A failed post-merge check files a bug.

## Design

### What a follow-up is

`followups.follow_up_kind(title) -> str | None` reads the markers that the filers already write in
the heading:

| Heading | Kind |
|---|---|
| ends `[postmerge <campaign> AC<n>]` | post-merge check |
| `followups.is_follow_up` is true (`nwfu:`, `nwfug:` and the old `wt` spellings) | review follow-up |
| contains `repeats.PREFIX` (`nwrep:`) | repeated-failure bug |
| ends `[checkfail <campaign> AC<n>]` (new, below) | failed post-merge check |

A wait's target is a follow-up when the idea behind it is one: an `idea` ref is that idea; a
`campaign` ref is that campaign's idea; a `spec` ref is the idea of the idea campaign that writes or
wrote that spec. A spec ref with no idea campaign is not a follow-up. The heading comes from the
newest idea campaign's stored idea snapshot, else from the idea file, so that a readiness pass does
not parse the ideas file again for an idea with a campaign (SPEC-0454). A target whose heading
cannot be read is not a follow-up.

### A wait the human ordered

A wait is ordered by the human when its record has `for_human: true`, or has `by: human` and
`source: option`. An `:AFTER:` property alone is not an order, because agents and filers write it
too. An old entry without `by` is not an order.

### New waits

The refusal message names the ref, its kind and the reason, for example:
`--after IDEA-12: IDEA-12 is a post-merge check, an automatic follow-up; no work waits on a
follow-up (SPEC-0818). Only a wait the human ordered is kept (--for-human).`

- **`nw queue add --after` and `nw queue after --add`** (`plan_add`, `plan_add_idea`,
  `plan_after`): a `ValueError` with that message when the actor is not `human` and `--for-human`
  is not given. The dry run shows it. `human` is what `_actor` returns, as for all SPEC-0669
  records.
- **The human's `--after` wins over `:AFTER:`**: a follow-up ref given with `--after` by the human,
  or with `--for-human`, is kept even when the idea's `:AFTER:` names it too. Its entry gets
  `source: option` and the command's record, on `queue add` (`_stamp_provenance`) as on
  `queue after --add`. Without this, `_stamp_provenance` would stamp it `idea_after`, and the
  wait would count as not ordered.
- **An idea's `:AFTER:`** read by `plan_add_idea`: a follow-up ref that comes from `:AFTER:` alone
  is left out of the plan and the add goes on. The dry run and the campaign ledger say which ref
  was left out and why.
- **A split remainder's needs note** (`remainders._filed_after`, `_queue_one`): the follow-up ref is
  left out of the part's `:AFTER:` and of its waits, the part is still filed and queued, and the
  remainder report says why. Failing the part would leave scope unqueued.
- **Order suggestions** (`ordering.py`, by hand or automatic): no suggestion proposes a wait whose
  target is a follow-up.

### Existing waits

`queue.ignored_wait(cfg, state, entry) -> str | None` returns the notice text for a stored entry
whose target is a follow-up and that the human did not order. Every place that acts on a campaign's
stored wait entries skips such an entry:

- readiness and lateness: `_after_blocked`, `resolve_dependency_conflicts` (so no conductor mail),
  `order_late.py`, `split_parts.py`, `roadmap_view.py` and `dashboard/idea_actions.py`;
- the spec's dependencies: `queue._must_depend_on` skips an ignored entry, so the spec writer is
  not told to put the follow-up's spec in `depends_on`, and a spec without it is accepted. This
  also holds for the rewrite that the conductor rule below asks for;
- ordering: the order facts (`ordering_facts.py`) leave ignored entries out of `after` and
  `waits`, so no chain, inherited priority or for-human rule follows from one.

`after_whys` itself does not change: it also answers whether an idea is built.

The first time the runner skips an entry it writes one `note` event on the campaign's ledger,
`wait on <ref> ignored: <kind>, an automatic follow-up (SPEC-0818)`, and records the ref in
`state["after_ignored"]` so that no second notice follows. The entry stays in `after`, so
`nw queue after --remove` still works.

### Spec writer and spec reviewer

- `personas/spec_writer.md`: never make a spec's start, a criterion, a Test plan step or a
  `(needs: …)` note depend on another spec's open post-merge check, or on an automatic follow-up
  idea. Build on what is merged.
- `personas/spec_reviewer.md`: such a condition is a `must_fix` finding whose `suggested_fix`
  removes it. A condition that the human asked for in their own words is not one.

### Lint

`postmerge.gating_mentions(body, open_checks)` (`src/nightwright/postmerge.py`), where
`open_checks` maps a spec id to its `AC<n>` keys with a `pending` or `failed` line.
`tools/spec_lint.py` calls it for every spec. A sentence is reported when all of these hold:

1. it stands outside code fences, in Goals, Decision, Design, Acceptance criteria, Test plan,
   Rollout or Open questions;
2. it names another spec with an open check, together with that check's `AC<n>` or the words
   `post-merge check`;
3. it has `only after`, `only once`, `only when`, `only if`, `not before`, `not until`, or one of
   `after`, `once`, `when`, `until` followed later by `pass`, `passes` or `passed`.

It is an error when the spec is new or changed against the merge base (`spec_changed`) and its
status is `draft`, `proposed`, `accepted` or `in-progress`, else a warning. The message names the
spec, the check and this spec. `docs/specs/SCHEMA.md` gets the rule under *Post-merge checks*.

### Conductor

`skills/nw-conduct/SKILL.md`, row `parked.implementer_blocked`: when the blocker is another spec's
open post-merge check, do not leave the campaign parked, add a wait or escalate. Run
`nw queue resume <id> --to SPEC_WRITING --note 'Remove the condition on <spec> <AC>: work never
waits on a follow-up (SPEC-0818)' --by conductor --decision '…' --rule parked.implementer_blocked
--yes`. The spec writer removes the condition, and the revised spec is the accepted copy that the
later steps and the close's drift check use. The row also says never to pass `--for-human` for a
wait on a follow-up unless the human ordered that wait.

### A failed check

`auto_decisions.settle_postmerge` already reads `passed` lines committed on the base branch. It also
reads `failed` lines there. For each such record that has none yet it files one `bug` idea in the
campaign's project, with the same epic as the check idea:
`Post-merge check AC<n> of SPEC-NNNN failed [checkfail <campaign> AC<n>]`, with the criterion and
the evidence in its log. The marker prevents a second bug. The idea is filed, not queued. It changes
no queued campaign, no wait and no priority. A failure to file is retried on a later tick.

## Alternatives considered

- **Refuse even the human's waits** — the rule keeps a wait the human ordered.
- **Delete existing waits** — ignoring keeps the record of who set them and can be read back.
- **Refuse the whole `queue add` for a follow-up in `:AFTER:` or in a needs note** — that would
  itself block planned work.
- **Lint every mention of another spec's check** — prose that only reports an open check is common
  and correct.

## Acceptance criteria

- [ ] `follow_up_kind` names each of the four kinds from a heading built by its filer, and returns
      None for an ordinary idea.
- [ ] `queue add --after` (spec and idea campaigns) and `queue after --add` by a non-human actor
      without `--for-human` are refused, dry run included, with a message naming the ref, the kind
      and the reason, for an idea ref, a campaign ref and a spec ref that lead to a follow-up.
- [ ] The same commands succeed for the human, and for another actor with `--for-human`; such a wait
      holds the campaign. This is also so when the idea's `:AFTER:` names the same ref:
      `queue add IDEA-X --after IDEA-F` by the human, with the follow-up IDEA-F in IDEA-X's
      `:AFTER:`, holds the campaign. A wait on an ordinary idea behaves as before.
- [ ] A follow-up in an idea's `:AFTER:` or in a split remainder's needs note creates no wait: the
      idea or part is still queued, and the ledger or report says why.
- [ ] A stored wait on a follow-up that the human did not order leaves the campaign ready, sends no
      conductor mail, requires no `depends_on` on the follow-up's spec and counts in none of the
      readers named under *Existing waits*; several ticks write exactly one notice. A split-off part
      wait (SPEC-0744) behaves as before.
- [ ] No order suggestion proposes a wait on a follow-up, and an ignored wait changes no order
      suggestion (no inherited priority, no move ahead).
- [ ] The spec writer and spec reviewer prompts hold the two rules.
- [ ] `spec_lint` errors on a new or changed unfinished spec with a gating sentence about another
      spec's open check, warns on an unchanged or `done` one, and reports nothing for a plain mention,
      the spec's own check, a passed check or a fenced example. It exits 0 on this repository.
- [ ] The conductor skill holds the rule, and a campaign parked `implementer_blocked` can be resumed
      to `SPEC_WRITING`: the writer gets the note, and the close's drift check accepts the revised
      spec.
- [ ] A `failed` line committed on the base files exactly one bug over several ticks and changes no
      queued campaign.

## Test plan

- **Automated tests:**
  - New `tests/test_followup_waits.py`, with `pytestmark = pytest.mark.fast`: the kinds; refusal and
    acceptance per actor, ref kind and command; `:AFTER:` and needs notes; readiness, the single
    notice, no conductor mail, the other readers; the human's `--after` on a ref that the idea's
    `:AFTER:` names too; an ignored wait on a follow-up that has a spec, where `must_depend_on`
    leaves the spec out and a spec without that `depends_on` is accepted; order suggestions, also
    that an ignored wait gives the follow-up no inherited priority and no move ahead; the split-off
    part wait; the persona and conductor skill texts; the resume to `SPEC_WRITING` with a note and
    the drift check on the revised spec.
  - `tests/test_postmerge_checks.py`: the failed-check bug (once, retried after a filing error,
    queue unchanged) and `gating_mentions`, including errors against warnings in `spec_lint`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** `python3 tools/spec_lint.py` exits 0.
- **Regression guard:** `tests/test_idea_after.py` and `tests/test_agentic_remainders.py` pass; the
  project's gates pass.

## Rollout / migration

No data migration. After the runner restarts, existing waits on follow-ups stop holding their
campaigns and each gets one notice. A campaign that only waited on one can then start.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
