---
id: SPEC-0715
title: "Ideas page, data: list, full detail and search documents shared with the terminal desk"
short_title: "Ideas page data documents"
status: accepted
owner: user
created: 2026-12-26
updated: 2026-12-26
source_idea: IDEA-1735
parent: SPEC-0711
tags: [dashboard, ideas]
---

## Context

The ideas page ([SPEC-0711](./0711-ideas-page-in-the-web-dashboard.md)) needs in the browser the
facts that the terminal's ideas tab shows. Today they are built inside `tui/`:
`tui/ideas_board.py` (`load_board`: buckets, spec status, project rail, activity),
`tui/ideas_queue.py` (queue runs) and `tui/model.py` (`load_detail`). The dashboard server has no
idea documents.

Measured on 2026-12-26 on the live store (1745 ideas: 734 open, 59 in flight, 679 built,
273 dropped), read only:

| Step | Time / size |
|---|---|
| `load_board`, new process with disk caches | 5.7 s (0.7 s again in the same process) |
| `load_detail` for every idea | 13.7 s |
| `identity.Index(cfg)` | 1.3 to 4.6 s |
| `Index.of_idea` for every idea | 3.8 s |
| the whole of the above, new process | 24 s |
| idea bodies (Summary, questions, Log) | 2.2 million characters |
| all detail view models as JSON | 3.2 MB |
| a list without bodies, approximate fields | 897 KB, 180 KB gzipped |
| one search over all bodies in memory | 0.04 s |

This work is far too slow for a request, and as a thread of the server it would compete with the
snapshot build ([SPEC-0705](./0705-dashboard-content-at-once-and-cheap-builds.md)) for the
interpreter lock.

## Goals / Non-goals

**Goals**
- Three read-only documents: the idea list, one idea in full, and search.
- The terminal and the browser read their facts from the same code.
- No request waits for an org parse, and the snapshot build does not get slower.

**Non-goals**
- A page, any visual decision, or links from other pages (IDEA-1736, IDEA-1737).
- Any write: no editing of ideas and no queue action.
- A change to what the terminal's ideas tab or `nw idea search` prints.

## Decision

The shared code moves out of `tui/`. A separate process builds all idea facts at once, only when
the ideas routes are asked for and a source has changed. The dashboard server answers three GET
routes from the last finished build, in memory, and never reads org itself.

## Design

### Shared code (moved, not copied)

- `tui/ideas_board.py` moves to `nightwright/ideas_board.py` and `tui/ideas_queue.py` to
  `nightwright/ideas_queue.py`. Importers and tests are updated; no copy stays in `tui/`.
- New `nightwright/idea_desk.py` takes from `tui/model.py`: `DeskRow`, `DeskDetail`, `split_log`,
  `_row_for`, `_dedupe_idea_tasks` (with its helpers) and `load_detail`. `tui/model.py` imports
  them.
- `load_detail` is split in two. `idea_facts(cfg, task) -> dict` returns the structured facts:
  the `idea_show_payload` fields, the question items, `split_log` entries and
  `next_step_for_idea`. `load_detail` only formats those facts into `DeskDetail`.
- The text for an idea without a spec link (`spec_label`, else "no spec yet", today in
  `tui/app.py` `_spec_lines`) becomes a property of `BoardItem` that both use.
- The score, snippet and order of `report.search_idea_tasks` become one pure function,
  `rank_idea_hits(tokens, candidates)`, over `score_idea_match`, `idea_match_snippet` and
  `_idea_freshness_key`. The command and the dashboard both call it.
- Nothing the build or the server imports may import `textual` or `nightwright.tui`.

### Build (`agentic/dashboard/ideas_build.py`)

One function, `build(cfg)`, calls `load_board` once, `idea_facts` once per idea and
`identity.Index(cfg)` once (SPEC-0677). It computes no bucket, status, run or link itself. It
enables the same disposable read caches as the `nw` command (SPEC-0652, SPEC-0700) and writes no
org, spec or campaign file.

It runs in a `multiprocessing` process of the `spawn` kind, so the server's threads never wait on
its interpreter lock. It writes `agentic/dashboard/ideas-build.json`
(`nw.dashboard.ideas.build.v1`, mode 0600, replaced atomically): the list document, the detail
documents by id, the search texts by id and `built_at`. The server reads that file into memory.

### Cache (`agentic/dashboard/ideas.py`)

- One cache for both listeners, beside the snapshot cache like the roadmap's
  (`roadmap.beside`). It is loaded on first use; `warm()` does not start a build.
- A request never waits for a build. With a document it is answered at once, and if the
  watermark moved a build starts in the background. With none, the answer is 503
  `{"loading": true}` with `Retry-After: 2`, as `server._loading` does, and a build starts.
- Watermark, checked at most once per `refresh_s`: path, mtime and size of the org sources
  (`org._iter_org_paths`), the internal and outbox spec files and the campaign state files.
  A document older than 300 s is rebuilt on the next request even if the watermark did not move.
- One build at a time. A new one starts no sooner than 60 s after the previous start, except
  after `expire()` (a dashboard write), which the snapshot cache's `expire()` calls too. So a
  change shows within about 90 s at the measured size; `built_at` tells the reader how old the
  data is.
- A build that fails or runs over 300 s (it is killed) keeps the previous document, and the list
  carries `error`. The watermark is stored only with a build that succeeds, so a later request
  tries again, under the 60 s rule.
- After a failed first build the routes answer 503 with the error until a later build succeeds;
  a request starts one, under the 60 s rule.
- After a restart the saved file is served at once, the list with `restored: true` and
  `saved_at`, each `rev` prefixed `last-`, and a build starts. A file that cannot be read, has
  another schema, is over a day old or is from the future is ignored (the rules of SPEC-0705).

### Routes (`agentic/dashboard/server.py`)

All three go through `_handle` after the identity check (SPEC-0428) and are GET only. Each
answer is `application/json` with `X-Content-Type-Options: nosniff`.

Each document has `rev`, a hash of all its other content (in the list, `built_at` and `error`
included). `rev` is the answer's ETag (`304` on a match), so a failed build changes the list's
ETag and a polling client sees `error`.

**Unknown is explicit** in all documents: a fact that is absent is `"none"` (decided),
`"not recorded"` (missing) or the terminal's own words ("no spec yet", "no spec link",
"(no project)"). No key is left out and no string is empty, except a body section, which is
`"none"` or an empty list.

**Sources of the links.** `project`, `spec` and `bucket` are the board's (`DeskRow.project`,
`BoardItem.link`, `BoardItem.bucket`), as the terminal shows them. `epic` is the `epic` of the
`Index.of_idea(id)` records (SPEC-0677), not `DeskRow.epic`, which reads only `:EPIC:`: an
epic named by the spec's `parent:` or an epic breakdown counts too. It is `none`,
`not recorded` or `conflict` as the resolver says. If several records name different epics, it
is `conflict`; if only some name one, it is that one; if none does, it is `not recorded` when
any record says so, else `none`.

**`GET /api/ideas`**, `nw.dashboard.ideas.v1`:
- `built_at`, `rev`;
- always `error` (`"none"` or the message of the last failed build), `restored` (boolean) and
  `saved_at` (`"none"` unless restored);
- `ideas`: one row per idea of the board, open and closed, with `id`, `title`, `project`,
  `epic`, `state`, `kind`, `tags`, `priority`, `bucket`, `spec` (`id`, `status`, `via`, or the
  text above), `rollup`, `open_questions`, `clock_open`, `created`, `updated`, `after`
  (prerequisite refs) and `runs` (`id`, `state`, `day`; every run, newest first). Times are
  absolute, never an age;
- `projects` (every field of each `Board.rail` and `Board.scoreboard` entry) and `activity`
  (`when`, `kind`, `id`, `text` of each `Board.activity` entry);
- `unaddressable`: the number of headings without an id, which have no row.

No Summary, question or Log text is in it. The body is gzipped once per `rev` and sent so when
the request accepts gzip (`Vary: Accept-Encoding`).

**`GET /api/ideas/<IDEA-N>`**, `nw.dashboard.idea.v1`: the list row, plus
- every fact of `idea_facts`: `summary`; `open_questions` and `resolved_questions` (`text`,
  `priority`, and the rationale when there is one); `log` (all entries, newest first);
  `clocked_hours`; `next`; workstream, handed off, explored count and time, folded into,
  superseded by, close reason, research and extensions;
- the spec's `title`, `outbound` and `exported`;
- `prerequisites`: the waits of all `Index.of_idea(id)` records, each once, with `ref`,
  `ref_kind`, `project`, `met`; else `"none"` or `"not recorded"`;
- `waited_on_by`: the inverse over all ideas, with `id`, `title` and the `ref` waited for (the
  idea or one of its specs).

An id that no idea has, or a malformed one, is 404.

**`GET /api/ideas/search?q=&limit=`**, `nw.dashboard.ideas.search.v1`: `query`, `total` and
`hits` (`id`, `score`, `snippet`), ranked by `rank_idea_hits` over heading, Summary, questions
and Log of the board's ideas. `limit` is 50 by default and at most 200. An empty `q` gives no
hits; a `q` over 200 characters is 400. Unlike `nw idea search`, an id held by two headings
appears once, as in the terminal desk.

### Org text is data

The documents carry org text as plain JSON strings, unchanged. The server turns no link or
markup into HTML.

## Alternatives considered

- **Build in a server thread** — no new process, but 24 s of Python work would slow every
  snapshot build that runs beside it.
- **Read one idea when it is asked for** — small memory, but the request would depend on line
  numbers that may have moved, and could then parse org.
- **Bodies in the list, search in the browser** — more than 3 MB per load, and a second ranking.

## Acceptance criteria

- [ ] `ideas_board`, `ideas_queue` and `idea_desk` live outside `tui/` with no copy left, and
      importing the dashboard's ideas modules imports neither `textual` nor `nightwright.tui`.
- [ ] For an idea of each bucket, the detail document and the terminal's `load_detail`,
      `BoardItem` and `campaigns_for` agree on every fact they give (`epic` is the resolver's).
- [ ] The list has one row per idea with the fields above, the per-project counts and the
      activity, and no body text.
- [ ] `epic`, `prerequisites` and `waited_on_by` match the identity resolver (an idea whose spec
      has a `parent` and that has no `:EPIC:` shows that epic), and `"none"` differs from
      `"not recorded"`.
- [ ] Search returns the ids, scores, snippets and order of `nw idea search` for the same store
      without duplicate ids, and keeps the limit rules.
- [ ] With a document built, the three routes answer while `org.load_tasks` in the server
      process raises; before the first document they answer 503 without waiting (loading, or the
      error after a failed first build).
- [ ] A changed org file, spec or campaign state starts one new build, not sooner than 60 s
      after the last one unless expired; without a request no build runs.
- [ ] A restart serves the saved document marked `restored`; a failed build keeps the old one,
      sets `error` and changes the ETag.
- [ ] A request that fails the identity check gets 403, another method 405, an unknown id 404.
- [ ] Summary text with HTML tags and org links comes back unchanged, as `application/json`.
- [ ] The snapshot and roadmap builds import no ideas module, and on the live store a snapshot
      build beside an ideas build takes at most 10% longer than alone.
- [ ] On the live store the build ends within 30 s, the list is at most 1.5 MB (300 KB
      gzipped), and each route answers from memory within 0.3 s. The measured figures are
      written under *As shipped*.

## Test plan

- **Automated tests:** new `tests/test_dashboard_ideas_integration.py` with
  `pytestmark = pytest.mark.integration`. Fixture: a store with ideas in every bucket, two
  projects, an epic, an idea whose spec has that epic as `parent` and that has no `:EPIC:`, a
  queue run, an `:AFTER:` chain, a long Log and HTML plus org links in a Summary. It asserts:
  - terminal and document agree per bucket; list fields, counts, activity, no body text, row
    size under 1 KB;
  - `epic` is the resolver's: the `parent` case, `none`, `not recorded` and `conflict`;
  - after a failed build, a request with the old ETag gets 200 with `error` set; after a failed
    first build, 503 with the error until a build succeeds;
  - prerequisites both ways; search equal to `search_idea_tasks`, limits and 400;
  - routes: loading 503, 403, 405, 404, ETag 304, gzip, content type, unchanged text;
  - `load_tasks` patched to raise in the server process; one real `spawn` build with the
    fixture config;
  - cache with an injected clock and builder: watermark, 60 s spacing, `expire()`, 300 s age,
    failure, restored file and its rejection cases;
  - a fresh interpreter importing the ideas modules has no `textual` or `nightwright.tui` in
    `sys.modules`; the snapshot and roadmap modules pull in no ideas module.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on the live store, read only:
  1. time `build(cfg)` in a new process and note the list size, plain and gzipped;
  2. time `snapshot.build(cfg)` alone and beside a running ideas build, three times each;
  3. start the dashboard of this checkout on a spare port, `curl` the three routes, note the
     times, and compare three ideas with `nw idea show`.
- **Regression guard:** the existing ideas board, ideas tab, idea search and dashboard tests
  pass with only their import paths changed.

## Rollout / migration

One change. No data moves. The routes change nothing visible until the page lands. The
dashboard server must be restarted to serve them.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
