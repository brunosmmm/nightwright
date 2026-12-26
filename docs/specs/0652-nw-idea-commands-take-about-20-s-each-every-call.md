---
id: SPEC-0652
title: "Fast idea commands: parse only the named idea, cache parsed tasks per file, one-call capture"
short_title: "Fast nw idea commands"
status: done
owner: user
kind: feature
created: 2026-12-25
updated: 2026-12-25
source_idea: IDEA-1633
tags: [cli, performance, org]
depends_on: [SPEC-0128, SPEC-0134, SPEC-0190]
parent: none
---

## Context

Every `nw idea` command that names an idea takes about 20 s (`show` 21.2 s wall, `log` 18.0 s in
one `load_tasks` call; box load about 15), so filing an idea with a summary and a log note takes
about a minute. `org_write.resolve_selector` (`src/nightwright/org_write.py:204`) calls
`org.load_tasks` (`src/nightwright/org.py:245`), which parses all 87 org files (3.1 MB, 7,867
headings) to return one task. The [SPEC-0134](./0134-mtime-cached-load-tasks-and-non-blocking-desk.md)
cache lives inside one process, so a CLI command never hits it.

Two costs dominate:

- orgparse reading headings and dates (about 15 s).
- `org._node_to_task` (12.4 s): orgparse finds a node's parent by walking back through earlier
  headings (14,101 calls, 8.9 million level comparisons), and `node.parent`, `node.tags`,
  `_project` and `_is_enrichment` all use it.

Parsing only the file that holds the id is not enough. The largest file, `ideas-archive.org`
(1.3 MB, 914 top-level entries), took 3.4 CPU s in orgparse plus 3.9 CPU s in `_node_to_task`
when measured alone on 2026-12-25 (load about 18). Its largest top-level subtree is 13 KB.

## Goals / Non-goals

**Goals**

- A command that names an idea by its exact `IDEA-<n>` id answers in under 2 s on this corpus,
  startup included, for reads and writes, and so does capturing an idea.
- Commands that need every task parse only the files that changed since they were last parsed.
- Building tasks from a parsed file is linear in the number of headings.
- One call captures an idea with its summary and first log note.
- Freshness ([SPEC-0128](./0128-tui-desk-resilience-to-external-idea-updates.md), SPEC-0134) and
  the write lock and drift checks ([SPEC-0190](./0190-concurrency-safe-org-writes-identity-checked.md))
  behave as today.

**Non-goals**

- Replacing or patching orgparse.
- A daemon, a database or an index that must be kept up to date.
- Reducing Python import and startup time.
- Changing selector precedence, error messages, the TUI poll or `org_files_mtime_signature`.
- Speeding `agentic/followups.find_marker`, which does not resolve a named idea.
- Removing cache entries of org files that no longer exist (they are never read).

## Decision

1. **Exact-id fast path.** For a selector that normalizes to `IDEA-<n>`, `resolve_selector`
   searches the text of every org file for that `:ID:` and parses only the top-level subtree that
   holds it, plus the file's header lines. Anything it cannot settle falls back to the full load.
   The next idea number comes from the same search, so capture never needs the full load.
2. **Per-file disk cache.** `load_tasks` keeps each file's parsed tasks under the nightwright
   cache dir and parses a file again only when its identity, the keyword settings or the parser
   changed.
3. **One pass for ancestors.** `load_tasks` carries parent, category and inherited tags along the
   node list on a stack and never asks orgparse for a parent.
4. **Keywords from the header.** `file_keywords` reads a file's keyword lines without parsing its
   headings.
5. **One-call capture.** `nw idea capture` gains `--summary` and `--note`.

## Design

### File header and keywords (`org.py`, `org_write.py`)

`_header_lines(lines)` returns the lines before the first heading (`^\*+ `) followed by every later
line that `orgparse.node.parse_comment` reads as `TODO`, `SEQ_TODO` or `TYP_TODO` (orgparse honors
those anywhere in a file). `file_keywords` (`org_write.py:171`) parses only these lines with the
same seeded `OrgEnv`, so its result equals today's.

All line indexing uses `str.splitlines()`, as orgparse does.

### Exact-id fast path

`org.find_tasks_by_id(cfg, task_id) -> list[Task]`:

1. For each path of `_iter_org_paths(cfg)`, read the file once. Skip it unless the text contains
   `task_id`.
2. Find the lines that are exactly an `:ID:` property with that value
   (`^\s*:ID:\s+<task_id>\s*$`).
3. For each hit, take the subtree from the nearest preceding `* ` heading (or the file's first
   heading if there is none) up to the next `* ` heading. Parse `header lines + subtree` with
   `orgparse.loads`, `filename` set to the real path, and add the offset so `Task.line` is the
   line in the whole file.
4. Keep the tasks whose `id` equals `task_id` (this drops quoted text and enrichment nodes).
   Two hits in one subtree parse it once.

`resolve_selector` returns the task when exactly one is found. Zero or several (an id reused
across rotated files, [SPEC-0267](./0267-reconcile-source-idea-walk-mislinks-old-specs-to.md) behavior unchanged) fall through to
the existing `load_tasks` path, which produces today's result or error. All other selectors
(title, topic key, `file:line`, other `:ID:` values) go there directly. The fast path reads the
disk every time and uses neither cache. `_fresh_idea` and every writer benefit through
`resolve_selector`; writers keep `_locate_headline` and the org write lock.

### Linear task building

A new `org._tasks_from_root(root, path, idea_keywords)` serves both the full load and the fast
path. It walks `root[1:]` once with a stack of ancestors. Each frame holds level, TODO keyword,
raw heading of the level-1 category, and inherited tags (the root's `FILETAGS`, then each
ancestor's `shallow_tags`). It passes tags and category into `_node_to_task` and decides
enrichment from the stack. `_project` and `_is_enrichment` stop using `node.parent`. Every `Task`
field equals what the current code produces, including the `:PROJECT:` override and the file-stem
fallback.

### Per-file disk cache

- Location: `<cfg["cache_dir"]>/org-tasks/<sha256 of real path>.json`. The environment variable
  `NW_ORG_CACHE_DIR` overrides that directory. A config without `cache_dir` has no disk cache,
  whatever the variable says, so the SPEC-0134 tests on such configs hold unchanged.
- Format: JSON (no pickle), mode 0600. Tags are stored as a list, dates and datetimes as ISO
  strings with their type preserved, clock pairs as two-item lists.
- Key, all of which must match: real path and configured path, size, `mtime_ns`, `ctime_ns`,
  inode, TODO keywords, idea keywords, and a parser stamp (sha256 of the sources of `org.py` and
  `topics.py` plus the orgparse version). `ctime_ns` and inode are added to the idea's list so
  that a restore that keeps size and mtime (`cp -p`, `rsync -t`) is still seen.
- Store only when the stat before reading equals the stat after parsing and the file's mtime is
  at least 100 ms old, so two writes within one timestamp tick cannot leave a stale entry.
- Write to a temp file in the same directory, then `os.replace`. Any error reading, decoding or
  validating an entry means parse the file and overwrite it. Any error writing is ignored. Neither
  prints a warning or fails the command.
- The SPEC-0134 in-process cache stays in front of it. `invalidate_tasks_cache()` drops only the
  in-process cache. The next `load_tasks` still validates each disk entry against the file's
  current stat, and the 100 ms rule keeps a write within one timestamp tick from being hidden.
  For a config with a disk cache this narrows SPEC-0134's "forces the next call to re-parse" to
  the changed files. Its many production callers thus do not re-parse unchanged files.

`tests/conftest.py` gains an autouse fixture that points `NW_ORG_CACHE_DIR` at a temporary
directory, so tests (and their subprocesses) never touch the user's cache.

The first full load after this ships, or after `org.py` changes, is as slow as parsing is after
item 3. Later ones parse only changed files.

### One-call capture (`cli.py`)

`nw idea capture TEXT… [--summary TEXT] [--note TEXT]`, also in the bare `nw idea TEXT…` form:
both names join the value-option list in `IdeaGroup.resolve_command` (`cli.py:383`). A given but
blank value is refused before anything is written. Under one `org_write_lock`, the command runs
`add_idea`, then `EX.set_summary`, then `EX.append_log` on the new id. The result equals the three
separate calls, so a `--note` moves a new `IDEA` to `INCUBATE`. If a later step fails, the error
names the captured id and the part that was not written. `skills/nw-capture/SKILL.md` documents
the one-call form.

The summary and note steps use the fast path.

### Next idea number (`org_write.py`)

`next_idea_number` collects the ids of all `^\s*:ID:\s+IDEA-(\d+)\s*$` lines in the files of
`_iter_org_paths`, then checks them from highest to lowest number with `find_tasks_by_id`
(passing the id as written) and returns 1 + the number of the first for which a returned task is
an idea (1 if none). It never runs the full load. A quoted id or a non-idea entry with a bigger
number is passed over, so the result equals today's. Capture therefore parses only header lines
and single subtrees, also right after the archive changed.

## Alternatives considered

- **Parse the whole file that holds the id** (the idea's wording): an archived idea would still
  cost several seconds. The subtree is a part of that file and keeps the same results.
- **Disk cache alone**: every write invalidates the written file, and re-parsing a large one on
  the next call misses the 2 s target.
- **Pickle cache**: loading it can execute code, and JSON is fast enough for this size.
- **A persistent id index**: one more thing to keep fresh. A text search of 3 MB takes about 10 ms.

## Acceptance criteria

- [x] For an exact id that occurs once, `nw idea show` (plain and `--json`), `summary --set`,
      `log --note`, `questions --add`, `tags` and `state` never run the full load and hand
      orgparse only header lines and the named idea's subtree. `capture`, with and without
      `--summary` and `--note`, also never runs the full load and hands orgparse only header
      lines and single subtrees, including right after the archive changed.
- [x] The next idea number equals the full load's answer; a quoted or non-idea
      `:ID: IDEA-<bigger>` does not change it.
- [x] The fast path returns a `Task` equal in every field (including `line`) to the one the full
      load returns, for an idea in the current file and in the archive, with `FILETAGS`, a
      file-own `#+TODO` placed after a heading, and hyphenated tags.
- [x] A reused id, an unknown id, a title, a topic key and a `file:line` selector give the same
      task or error message as before. An `:ID:` line quoted in a note does not match.
- [x] `file_keywords` returns what a whole-file parse returns, without parsing headings.
- [x] `load_tasks` never calls orgparse's parent lookup, and its tasks match orgparse's inherited
      tags, category and enrichment exclusion on a nested fixture.
- [x] A second process-fresh `load_tasks` on an unchanged corpus parses no file; after one file
      changes, it parses only that file.
- [x] A changed keyword setting, a changed parser stamp, or a rewrite that keeps size and mtime
      causes a re-parse.
- [x] A truncated, garbage, wrong-shape or unwritable cache entry gives correct tasks with no
      error, and a readable directory gets the entry rebuilt.
- [x] Cached tasks equal freshly parsed ones in every field, including value types.
- [x] After `invalidate_tasks_cache()`, `load_tasks` parses exactly the changed files, including
      one rewritten immediately after it was first read.
- [x] `nw idea "T" --summary S --note N` and `nw idea capture` with the same options create one
      idea with that Summary, one Log entry and state `INCUBATE`; a blank value writes nothing.
- [x] Existing drift, lock and freshness tests pass unchanged.
- [x] On the real corpus, at a load average below the core count and with a warm cache,
      `show`, `summary` and `log` on an exact id each finish in under 2 s, including an archived
      idea, and capture with `--summary` and `--note` does too, also right after an archived
      idea was written.

## Test plan

- **Automated tests:** new `tests/test_org_task_cache.py`, with
  `pytestmark = pytest.mark.fast`.
  - A generator builds a corpus of this size (87 files, about 7,900 headings, one archive of over
    1 MB). A spy on `orgparse.loads` / `orgparse.load` records the files and line counts parsed.
    Each command in the first criterion runs through `CliRunner` with the full load patched to
    raise: only the target file is parsed, and only header plus subtree. No timing assertions,
    and no full load of the large corpus.
  - On the same corpus, after rewriting the archive: `nw idea capture`, plain and with
    `--summary` and `--note`, under the same spy and patched full load.
  - Next idea number: a quoted `:ID: IDEA-<bigger>` line in a note and a non-idea entry with a
    bigger id leave the number unchanged; reused ids, an archived highest id and an empty corpus.
  - On small fixtures: fast path versus full load equality; fallback cases; `file_keywords`
    equivalence; orgparse's `OrgNode._find_parent` patched to raise during `load_tasks`, with
    expected tags, projects and excluded enrichment.
  - Disk cache: parse counts after `invalidate_tasks_cache()`, on a config with `cache_dir`:
    none on an unchanged corpus, exactly the changed file, including one rewritten immediately
    after it was first read; keywords, parser stamp, same-size same-mtime rewrite, damaged and unwritable
    entries, round-trip equality with `SCHEDULED`, `DEADLINE`, `CLOSED`, open and closed clocks,
    and a just-written file not being stored. Fixtures backdate mtimes with `os.utime` so
    entries are stored.
  - `tests/test_idea_capture_guard.py` (keeps its one marker): one-call capture in both forms,
    blank values, and the partial-failure message.
  - Run the new and changed files, `tests/test_org.py`, `tests/test_org_write.py` and
    `tests/test_org_write_race.py`. `python3 tools/test_tiers.py --check` exits 0 and
    `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** record the load average and the numbers under *As shipped*.
  - `time uv run nw idea show <current id> --json` and the same for an archived id.
  - On a copy of the org corpus with a temporary config (never the real files), time `summary`,
    `log` and one-call capture, and capture again right after `summary` on an archived idea.
  - On that copy, `nw ideas --json` from `main` and from the branch are identical, cold and warm.
- **Regression guard:** the existing org and TUI tests pass unchanged at the queue's gates.

### Test record (2026-12-25)

- `uv run pytest -q -n 4 tests/test_org_task_cache.py tests/test_idea_capture_guard.py
  tests/test_org.py tests/test_org_write.py tests/test_org_write_race.py
  tests/test_test_waits.py`: 124 passed.
- Existing freshness tests, also run because the gates leave out the `tui` tier:
  `tests/test_tui_resilience.py`, `test_idea_after.py`, `test_archive_path_default.py`,
  `test_outbox_migrate.py` and the other `test_org_*.py` files, together with the ones above:
  204 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected tests were left to the queue's gates.
- After the first gate run (one failure, an unreadable ideas file): `test_idea_link.py`,
  `test_org_task_cache.py` and `test_idea_capture_guard.py`, 117 passed; `test_org.py`,
  `test_org_write.py` and `test_org_write_race.py` passed again.
- After review, tests were added for the default cache location, an unreadable file when taking
  the next number, an idea quoting its own `:ID:`, a rewrite during a parse, the single capture
  lock and one-option capture: `test_org_task_cache.py` and `test_idea_capture_guard.py`, 89
  passed. Each of the first five new checks failed with its behavior deliberately broken.
- Manual verification: see *As shipped*.

### As shipped (2026-12-25)

Built to Design, with these differences:

- **Line splitting.** The fast path and `file_keywords` cut a file at `\n` only and call
  `orgparse.loadi`, not `str.splitlines()` and `orgparse.loads`. The full load (`orgparse.load`
  on a file) cuts at `\n` only, so `splitlines()` would shift `Task.line` after a pasted U+2028
  or form feed. The test spy sits on `orgparse.parse_lines`, which `load`, `loads` and `loadi`
  all go through.
- **Unreadable file.** When the fast path cannot read an org file, `resolve_selector` falls back
  to the full load, which can answer from the in-process cache or raises as before.
  `next_idea_number` does not fall back that way: skipping a file could hand out a used id.
- **`:ID:` search.** Both text searches also accept `:ID:IDEA-<n>` with no space, which orgparse
  reads as the same property.
- **Stale-write guard.** The 100 ms age is measured from just before the file is read, not from
  the time of storing, so a long parse cannot make a just-written file look old enough.
- **Parser stamp.** The source hash is taken when `org.py` is imported, so a long-running process
  never stores old-parser results under a newer stamp.
- **Bare form.** Options follow the text (`nw idea "T" --summary S`), as for the other capture
  options.

Manual verification, on a machine with 8 cores. The load average was **10.6 to 12.6, above the
core count** the last criterion names, so these timings were taken under a harder condition
than it asks for. Writes ran on a temporary copy of the org corpus (87 files, 2.8 MB) with a
temporary config, data, cache and `HOME`; `NW_PERSONA_RUN` was unset for those runs only.

| Command (current IDEA-1615, archived IDEA-661) | current | archived |
|---|---|---|
| `show --json` (real corpus, read only) | 1.09 s | 1.16 s |
| `show --json` (copy) | 1.22 s | 1.17 s |
| `summary --set` | 1.33 s | 1.27 s |
| `log --note` | 1.21 s | 1.41 s |

- Capture with `--summary` and `--note`: 1.56 s. Again right after writing an archived idea's
  Summary: 1.48 s. `nw idea --help` (startup alone) took 0.92 s.
- `nw ideas --json` from the merge base and from the branch, cold and warm, were byte-identical
  (with `specs_dir` pointed at one shared copy of the docs). It took 30 s on the base, 42 s cold
  and 17 s warm; `load_tasks` itself took 0.45 s warm.
- All 2,244 tasks from `load_tasks` were identical between base and branch in every field. For
  all 1,643 `IDEA-` ids the fast path equalled the full load, the next idea number matched
  (1644) and `file_keywords` matched a whole-file parse on every file.

## Rollout / migration

No data migration. The cache is created on first use and may be deleted at any time.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual timings recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

_(none)_
