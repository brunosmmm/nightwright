---
id: SPEC-1004
title: nw campaign show prints agents' decisions and finding pictures in full
short_title: "Show decisions in campaign show"
status: accepted
owner: user
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2537
parent: none
kind: feature
depends_on: [SPEC-0993, SPEC-0994]
---

## Context

`nw campaign show ID -x` is documented to print each story line's details. The `agent_decisions`
event ([SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md)) has no handler in the
story builder (`src/nightwright/agentic/timeline.py`, `_Builder.feed`), so it falls through to the
generic `type (by): k=v` form, where every value is cut to 60 characters and the line to 160. The
reader sees part of the first title: no reason, no further decision, no picture. This was seen on
ATSCONTROLLER-0006-20261230-aa50 on 2026-12-30.

Review findings have a related gap. Finding events hold no pictures (SPEC-0993 keeps them only in
the attachment store), so `-x` shows none of them.

The run page already shows both
([SPEC-0994](./0994-show-stored-pictures-on-the-run-page-and-list.md)). The story document built by
`timeline.story` is shared by `nw campaign show`, the dashboard campaign page and the terminal app.

```nw-picture
part: History
picture: none
```

## Goals / Non-goals

**Goals**
- The story shows one readable line for each `agent_decisions` event: who decided and how many
  decisions.
- `nw campaign show -x` lists every decision in full: title, reason, metadata and the path of each
  stored picture.
- `nw campaign show -x` shows the stored pictures of review findings.
- The `--json` story carries the same data.

**Non-goals**
- Changes to the web page's code and to `nw attachments list`.
- Changing what is recorded: ledger events, the attachment index and the stored files stay as they
  are.
- Showing a finding's metadata, pictures added with `--attach` and gate pictures in the story.
- Details in the terminal app: it gets the readable line only.

## Decision

The story builder gets a handler for `agent_decisions` that writes one readable line.
`nw campaign show` also gives the builder the campaign's stored pictures, read from the attachment
store, and only then does the story carry the decisions and the finding pictures as structured
fields. `-x` prints those fields in full, without clipping. The dashboard and the terminal app give
no pictures, so they gain only the readable line in place of the cut one.

## Design

### The line

`_Builder._ev_agent_decisions` adds one line: `<persona> reported <N> decision(s) (<run_id>)`, for
example `implementer reported 2 decisions (001-implementer)`. A missing persona reads `an agent`;
a missing run id drops the parentheses. The line has category `notes` (as the fallback line has
today), is not quiet and has no `children`. A `decisions` value that is not a list counts as empty,
and an item that is not an object is left out; neither raises.

### Stored pictures

A new function in `src/nightwright/agentic/attachments.py`,
`story_pictures(cfg, state) -> dict`, reads the index of the campaign's project and keeps the
records of this campaign. It returns:

- `paths`: `{sha256: absolute path}` for every file of those records whose stored file exists. The
  decisions in the ledger event hold no file type, so the path comes from the index.
- `findings`: `{(run_id, title): [{sha256, role, caption, path}]}` from the finding records, one
  entry per checksum. `path` is null when the stored file is gone.

It only reads, creates nothing and never raises: a store or a record that cannot be read is left
out.

### Story document

`timeline.story` takes a new keyword, `pictures` (the result of `story_pictures`, default None).
`timeline.py` still reads no files. When `pictures` is given:

- The decisions line has `decisions`: a list, in event order, of
  `{title, reason, metadata, files: [{sha256, role, caption, path}]}`. `title` and `reason` are
  whole. An older event's `about` list is shown as `metadata: {"about": [...]}`, as
  `_with_metadata` does. `path` is null when `paths` has no entry for the checksum.
- A finding's child line, or its own line when it has no run line, has `pictures` when `findings`
  has an entry for the event's `run_id` and its title, cleaned by `clean_text(title, TITLE_MAX)` as
  the record's title is. Two findings of one run with the same title show each other's pictures.

The pictures are fields of the finding's child, not further children, so `_move_findings_first`
and the finding counts are unaffected. Without `pictures`, the document has neither field. The
schema name stays `nw.campaign.story.v1`: the fields are additions.

### Terminal text

`timeline.text_lines` with `expand` prints, under the decisions line:

```
implementer reported 2 decisions (001-implementer)
  1. <title>
     reason: <reason>
     <key>: <value>, <value>
     picture (proposed): <path>
       <caption>
  2. <title>
```

Under a finding with pictures it prints the same `picture (<role>): <path>` and caption lines.
Empty reason, metadata and caption print no line. A picture with no path prints
`picture (<role>): <sha256> (not in the store)`. Collapsed, the decisions line ends in `[+N]`, as
other lines with hidden details do; finding pictures do not change a collapsed line.

A picture line has tone `path`. `_print_story` in `src/nightwright/agentic/cli_campaign.py` prints
lines of that tone without wrapping, so a path is never split, also when the output is piped. Other
lines wrap as today; none is clipped.

`campaign_show` passes `pictures=ATT.story_pictures(cfg, st)` to `TL.story`, for both the text and
the `--json` output. `--raw` is unchanged.

## Alternatives considered

- **Put the paths in the `agent_decisions` event** — it would not help campaigns already recorded
  or finding pictures, and a stored absolute path goes stale when the data folder moves.
- **Write the details as child lines of the story** — the dashboard and the terminal app would show
  them too, the run page would list decisions twice, and each path would need filtering out there.
- **Only raise the clip widths of the fallback line** — still no readable list and no paths.

## Acceptance criteria

- [ ] A campaign with an `agent_decisions` event of two decisions shows, without `-x`, one line
      with the persona, the run id and the count 2, ending in `[+2]`, and no raw `decisions=`
      text.
- [ ] With `-x`, every decision is listed with its whole title, its whole reason (also one of 2000
      characters), every metadata key and value, and each picture's role, caption and path.
- [ ] With `-x`, a review finding with stored pictures shows each picture's role, caption and path
      under that finding, also after findings are moved first in a run or review round. A finding
      without pictures shows nothing extra.
- [ ] A picture path is printed unbroken on one line at a terminal width of 80.
- [ ] A decision picture whose record or stored file is missing is named by checksum with
      `(not in the store)`; a missing or unreadable index never makes the command fail.
- [ ] `nw campaign show --json` gives, in `story`, the decisions line's `decisions` and each
      finding's `pictures` with the same title, reason, metadata, role, caption and path.
- [ ] `timeline.story` without `pictures` gives the readable decisions line and no `decisions` or
      `pictures` field, so the dashboard document holds no picture path from the story.
- [ ] An `agent_decisions` event with `about` in place of `metadata`, or with a malformed
      `decisions` value, is shown without an error.

## Test plan

- **Automated tests:**
  - `tests/test_campaign_timeline.py` (extend; keeps its one `fast` marker): the line's text and
    `[+N]`; `-x` text from `text_lines` for two decisions with a 2000-character reason and
    metadata; finding pictures in a review round after `_move_findings_first` and on a finding with
    no run line; a finding without pictures; no `decisions` or `pictures` field without the
    keyword; `about` and malformed events.
  - `tests/test_attachments_list.py` (extend; keeps its one marker): `story_pictures` keeps only
    the campaign's records, keys findings by run id and title, leaves out a removed file's path and
    returns empty for a missing or torn index; `nw campaign show -x` over records written by
    `attachments.record`, at width 80, prints every picture path whole; `--json` carries the same
    facts.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none needed; the CLI test reads the command's real output.
- **Regression guard:** `tests/test_dashboard_story.py` passes unchanged, and the project's gates
  pass.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
