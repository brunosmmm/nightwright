---
id: SPEC-0613
title: "Flow V5: artifact dataflow between personas"
status: proposed
owner: user
created: 2026-12-22
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, visualization, observability]
parent: SPEC-0608
source_idea: IDEA-1528
depends_on: [SPEC-0430, SPEC-0554, SPEC-0555, SPEC-0609, SPEC-0611]
---

## Context

[SPEC-0611](./0611-flow-v3-campaign-flow-graph-in-the-drilldown.md) draws the full flow of one
campaign in the dashboard drilldown, with review expanded into packet, reviewers, collator and
triage. The three edges inside `REVIEWING` carry no number, so the graph shows that the personas
ran but not what passed between them.

The data is on disk in the campaign directory, only as files:

- `packet-loop-N.json` (`nw.review_packet.v1`, `agentic/packet.py`): what the reviewers were given,
  with the acceptance criteria, the marshal's `ac_map` and the prior findings. Its diffs are
  `packet-loop-N.diff` and `packet-loop-N.delta.diff`.
- `findings-loop-N.json` (`nw.collated_findings.v1`, `agentic/collator.py`): every reviewer finding
  (`inputs`) and the merged, scoped records (`collated`). Status is `done`, `failed` or `skipped`.
- The ledger: reviewer `run.start` (with `loop`) and `run.end` (with `verdict`), `findings_collated`,
  and `followup` events naming the idea each finding was filed into.

`N` is `counters.loops + 1` when the file is written (`packet.loop_of`). It can skip values, and
it repeats after the loop counter is reset, in which case the newer file overwrites the older one.
The packet and collator flags are separate, and most campaigns ran with neither.

This is the fifth child of
[SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) and serves its goal G3 (dataflow).

## Goals / Non-goals

**Goals**
- Per review loop, show on the review edges what moved: acceptance criteria covered, findings
  raised, merged, in scope and out of scope.
- Show each reviewer's verdict and findings, and the follow-up idea of out-of-scope findings.
- Open the artifacts behind those numbers, read-only.
- Say "not recorded" where there is no artifact, never zero.

**Non-goals**
- Backfilling or rebuilding artifacts for campaigns that ran without them.
- Keeping the overwritten files of a reused loop number, or changing what the queue writes.
- A general file browser: no run directories, streams, gate logs or spec files.
- Syntax highlighting, diff rendering, download or search in the viewer.
- Artifacts on the compact cards, the roadmap or the aggregate (V6).

## Decision

A new read-only module, `agentic/artifacts.py`, builds one per-loop summary from the artifact files
and the ledger, and serves single artifacts by a closed set of names with a size cap. The drilldown
document carries the summary, the CLI prints the same payloads, and `flow.js` labels the three
review edges for the loop picked in a selector. The page only displays: all counting and joining
is done on the server side.

## Design

### Summary (`agentic/artifacts.py`, `nw.flow.artifacts.v1`)

`summary(cfg, cid, state, events) -> dict`, from the already-read ledger:

```
{schema, campaign, recorded: bool,
 loops: [{loop, overwritten: bool,
   packet: null | {mode, acs: [{id, coverage: covered|partial|none|null}],
                   covered|null, partial|null, none|null,
                   prior: {open, fixed, waived}},
   collation: null | {status: done|failed|skipped, raised, merged, in_scope, out_of_scope,
                      out: [{id, persona, title, tie, reason, idea_id|null}]},
   reviewers: [{persona, run_id, verdict|null, score|null, findings|null, in_scope|null,
                out_of_scope|null, artifact|null}],
   artifacts: [name]}]}
```

- **`recorded`** is true when the campaign directory has at least one parseable
  `packet-loop-N.json` or `findings-loop-N.json` of the right schema. When false, `loops` is empty.
- **Loops:** when `recorded`, one entry per `N` found in either file name or in a reviewer
  `run.start`, ascending. A missing, unparseable, oversized (over 4 MiB) or wrong-schema file gives
  `packet: null` or `collation: null`; it never raises.
- **Packet:** `acs` follows the packet's `acs`; `coverage` comes from `ac_map`, null for a criterion
  the map lacks. When `ac_map` is null, every `coverage` and the three counts are null. `prior`
  counts the packet's `findings` by `status`.
- **Collation totals:** `raised = len(inputs)`; `merged` is the sum of `len(r.merged)` over
  `collated`; `in_scope` and `out_of_scope` count `collated` records by `scope`. So
  `raised == merged + in_scope + out_of_scope`. A `failed` file holds the fallback records (all in
  scope); a `skipped` one is all zeros, which are real zeros.
- **Out of scope:** one `out` row per member finding (canonical and merged ids,
  `collator.scope_map`), with persona, title and files from `inputs`. `idea_id` is that of the
  `followup` event whose `key` equals `followups.finding_key(spec_id, title, files)`, else null
  (capped or not filed).
- **Reviewers:** personas from `persona_defs.reviewer_names(root)` plus any persona in `inputs`.
  The run is the newest `run.start` of that persona with this `loop`; when the findings file names a
  collator `run_id`, only runs started before that run count. `verdict` and `score` come from its
  `run.end` when `verdict_ok`. `findings`, `in_scope` and `out_of_scope` count that persona's
  `inputs` by the scope of their record (merged findings inherit it), and are null without a
  collation. `artifact` is `verdict-<run_id>.json` when there is a valid verdict.
- **`overwritten`** is true when the ledger has more than one `findings_collated` event for this
  loop number. The page then says that only the latest collation is shown.
- **`artifacts`** lists the names below that exist for this loop.

### One artifact (`nw.flow.artifact.v1`)

`read(cfg, cid, name, events) -> dict | None` returns
`{schema, campaign, name, bytes, truncated, text}`. `name` must fully match one of:

| Name | Source |
|---|---|
| `packet-loop-N.json` | file in the campaign directory |
| `packet-loop-N.diff`, `packet-loop-N.delta.diff` | file in the campaign directory |
| `findings-loop-N.json` | file in the campaign directory |
| `verdict-<run_id>.json` | the `verdict` of that reviewer run's `run.end` in the ledger |

`N` is `[1-9][0-9]{0,3}`; `<run_id>` is `[0-9]{3,}-[a-z0-9_]+` and must be a reviewer run of this
campaign. No other path is ever opened. A symlink or non-regular file is refused. `bytes` is the
full size; `text` is at most the first 262144 bytes (`truncated` then true), decoded as UTF-8 with
replacement and passed through `dashboard/campaign.clean`'s control-character rule. Anything else
returns None.

### CLI (`cli_campaign.py`)

- `nw campaign artifacts CAMPAIGN [--json]`: the summary. The text form prints one block per loop,
  or `artifacts not recorded`.
- `nw campaign artifacts CAMPAIGN NAME [--json]`: one artifact. An unknown name or missing file
  exits non-zero with a message.

### Server

- `nw.dashboard.campaign.v1` gains the key `artifacts` (the summary), built from the same ledger
  read as `flow`. It fails alone (`{"error": ...}`).
- `GET /api/campaigns/<cid>/artifacts/<name>` returns the artifact document, behind the same
  authentication as the other reads. The path is not percent-decoded. 404 for an unknown campaign,
  name or file.

### Page (`flow.js`, `app.js`, `index.html`, `app.css`)

- **Loop selector:** buttons in the Flow card, one per entry of `loops`, the newest selected by
  default. The choice survives a refetch, falls back to the newest if it disappears and is cleared
  when another campaign opens.
- **Edge labels:** `renderFlow` takes `opts.edgeLabels = {edge id: [lines]}` and draws them beside
  the edge without changing its `is-internal` class. `flow.js` names no node or edge id;
  `app.js` builds the map:

| Edge | Label | Without the data |
|---|---|---|
| `review_packet>reviewers` | `AC <covered>/<total>` | `AC not recorded` |
| `reviewers>collator` | `raised <n>` | `not recorded` |
| `collator>review_triage` | `in <n> · merged <n>`, then `out <n>` | `not recorded` |

  Labels obey SPEC-0611's rules: at least 10 units, no overlap or clipping at 360 px. The graph's
  `aria-label` stays the caption; the panel below is the text equivalent of the labels.
- **Loop panel,** under the graph: the totals; one row per reviewer (verdict, score, findings, in
  and out); the out-of-scope findings with their follow-up idea id or `follow-up not filed`; each
  criterion with its coverage (`covered`, `partial`, `none`, `not recorded`); a `collation failed`
  or `overwritten` note where it applies; and a button per artifact.
- **Viewer:** a card `#drill-artifact` with the name, the text in a `<pre>`, a close button and,
  when truncated, `showing the first 256 KiB of <bytes> bytes`. It is fetched on demand and a
  drilldown refetch neither refetches nor closes it. A failed fetch shows `artifact not available`.
- `recorded: false` shows `artifacts not recorded`, with no selector and no edge labels. An
  `artifacts` error or a missing key shows `artifacts not available`; the graph still draws.
- All text enters through `textContent`; the CSP does not change.

## Alternatives considered

- **Full per-reviewer figures on the edges** — unreadable at 360 px; the edges carry totals and the
  panel carries the detail.
- **Deriving loops from the ledger alone** — `findings_collated` has no titles, merges or coverage,
  and the epic requires numbers equal to the files.
- **Serving any file under the campaign directory with a path check** — a wider surface (streams,
  prompts, logs) for the same need.
- **Embedding artifact texts in the drilldown document** — the diffs would be resent on every queue
  change.
- **Numbering review passes instead of using the file's `N`** — it would not match the file names,
  and the overwritten files are gone anyway.

## Acceptance criteria

- [ ] For each loop with a findings file, `raised`, `merged`, `in_scope` and `out_of_scope` equal
      direct counts over that file, and `raised == merged + in_scope + out_of_scope`.
- [ ] For each loop with a packet, the criterion list and coverage counts equal its `acs` and
      `ac_map`; a null `ac_map` shows as not recorded, not zero.
- [ ] Each reviewer row shows the verdict and score of its `run.end` for that loop, and finding
      counts equal to that persona's `inputs` by scope.
- [ ] Each out-of-scope finding shows the idea id of its `followup` event, or `follow-up not filed`.
- [ ] The three review edges show the selected loop's figures, and the selector changes them.
- [ ] Every name in `loops[].artifacts` and every reviewer `artifact` opens in the viewer.
- [ ] Any other name, a traversal or percent-encoded path, a symlink and a verdict of a
      non-reviewer run are refused (404 over HTTP, non-zero exit in the CLI).
- [ ] An artifact over 262144 bytes is cut at the cap, reports its full size and says it is
      truncated.
- [ ] A campaign without the files says `artifacts not recorded`; one with only the packet or only
      the findings shows the other part as not recorded.
- [ ] A reused loop number shows the latest files and says an earlier collation was overwritten.
- [ ] A corrupt artifact file blanks only its own part; the drilldown, graph and other loops work.
- [ ] `nw campaign artifacts CAMPAIGN [NAME] --json` equals the drilldown's `artifacts` and the
      route's document for the same files.
- [ ] The artifact route requires the same authentication as the other reads, and serving the
      summary or an artifact writes nothing to the campaign directory.
- [ ] No queue-side module imports `agentic/artifacts.py`; no new dependency, build step, external
      request or CSP change.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_artifacts.py` (new, `pytestmark = pytest.mark.fast`): totals and the
    identity with merged and out-of-scope findings; `done`, `failed` and `skipped` files; null and
    partial `ac_map`; packet-only, findings-only and neither; follow-up join including an unfiled
    finding; reviewer run choice with a retry, a later uncollated run and a reused loop number;
    skipped loop numbers; corrupt and oversized files; every allowed name; refused names, symlink
    and non-reviewer verdict; truncation at the cap; both CLI forms, text and `--json`.
  - `tests/fixtures/dashboard_data.py`: add a campaign with two loops of lean artifacts; the
    existing campaigns serve as the ones without.
  - `tests/test_dashboard_campaign.py`: the `artifacts` key, its isolated failure, the artifact
    route (200, 404, encoded traversal, unauthenticated) and CLI parity on the real server.
  - `tests/test_dashboard_flow_drill.py`: under node on that real output, edge labels, selector,
    selection kept across a redraw, panel texts, viewer open, truncated, failed and closed, and the
    "not recorded" and "not available" states; label geometry at the 360 px width.
  - Extend the read-only, import-graph and assets/CSP dashboard tests to cover the new route and
    module.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** against the real data dir, in a desktop browser and on the phone, light
  and dark: open a lean campaign with at least two loops (for example `SPEC-0468-20261116-be57`),
  compare each loop's numbers with `jq` over its files and open every artifact; open one older
  campaign and see `artifacts not recorded`. Record the results here.
- **Regression guard:** affected tests (`python3 tools/affected_tests.py --run uv run pytest -q`),
  including the existing flow, drilldown and page-logic tests unchanged in behavior;
  `python3 tools/spec_lint.py`.

## Rollout / migration

No migration or flags: the summary is derived on read, and old campaigns show "not recorded".

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed and recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated.
