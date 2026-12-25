---
id: SPEC-0652
title: "Fast idea commands: parse only the named idea, cache parsed tasks per file, one-call capture"
short_title: "Fast nw idea commands"
status: proposed
owner: user
kind: feature
created: 2026-12-25
source_idea: IDEA-1633
tags: [cli, performance, org]
depends_on: [SPEC-0128, SPEC-0134, SPEC-0190]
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
  startup included, for reads and writes.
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
  `NW_ORG_CACHE_DIR` overrides the directory. With neither set, there is no disk cache.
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
- The SPEC-0134 in-process cache stays in front of it. `invalidate_tasks_cache()` also makes the
  next `load_tasks` in this process skip disk reads, so it still forces a full re-parse.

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

`add_idea` still takes the next number from all ideas through `load_tasks`, served by the disk
cache. The summary and note steps use the fast path.

## Alternatives considered

- **Parse the whole file that holds the id** (the idea's wording): an archived idea would still
  cost several seconds. The subtree is a part of that file and keeps the same results.
- **Disk cache alone**: every write invalidates the written file, and re-parsing a large one on
  the next call misses the 2 s target.
- **Pickle cache**: loading it can execute code, and JSON is fast enough for this size.
- **A persistent id index**: one more thing to keep fresh. A text search of 3 MB takes about 10 ms.
- **`next_idea_number` by text search**: would count ids quoted in notes. The cache makes the
  exact method cheap.

## Acceptance criteria

- [ ] For an exact id that occurs once, `nw idea show` (plain and `--json`), `summary --set`,
      `log --note`, `questions --add`, `tags` and `state` never run the full load and hand
      orgparse only header lines and the named idea's subtree.
- [ ] The fast path returns a `Task` equal in every field (including `line`) to the one the full
      load returns, for an idea in the current file and in the archive, with `FILETAGS`, a
      file-own `#+TODO` placed after a heading, and hyphenated tags.
- [ ] A reused id, an unknown id, a title, a topic key and a `file:line` selector give the same
      task or error message as before. An `:ID:` line quoted in a note does not match.
- [ ] `file_keywords` returns what a whole-file parse returns, without parsing headings.
- [ ] `load_tasks` never calls orgparse's parent lookup, and its tasks match orgparse's inherited
      tags, category and enrichment exclusion on a nested fixture.
- [ ] A second process-fresh `load_tasks` on an unchanged corpus parses no file; after one file
      changes, it parses only that file.
- [ ] A changed keyword setting, a changed parser stamp, or a rewrite that keeps size and mtime
      causes a re-parse.
- [ ] A truncated, garbage, wrong-shape or unwritable cache entry gives correct tasks with no
      error, and a readable directory gets the entry rebuilt.
- [ ] Cached tasks equal freshly parsed ones in every field, including value types.
- [ ] `invalidate_tasks_cache()` still forces a re-parse with the disk cache enabled.
- [ ] `nw idea "T" --summary S --note N` and `nw idea capture` with the same options create one
      idea with that Summary, one Log entry and state `INCUBATE`; a blank value writes nothing.
- [ ] Existing drift, lock and freshness tests pass unchanged.
- [ ] On the real corpus, at a load average below the core count and with a warm cache,
      `show`, `summary` and `log` on an exact id each finish in under 2 s, including an archived
      idea, and capture with `--summary` and `--note` does too.

## Test plan

- **Automated tests:** new `tests/test_org_task_cache.py`, with
  `pytestmark = pytest.mark.fast`.
  - A generator builds a corpus of this size (87 files, about 7,900 headings, one archive of over
    1 MB). A spy on `orgparse.loads` / `orgparse.load` records the files and line counts parsed.
    Each command in the first criterion runs through `CliRunner` with the full load patched to
    raise: only the target file is parsed, and only header plus subtree. No timing assertions,
    and no full load of the large corpus.
  - On small fixtures: fast path versus full load equality; fallback cases; `file_keywords`
    equivalence; orgparse's `OrgNode._find_parent` patched to raise during `load_tasks`, with
    expected tags, projects and excluded enrichment.
  - Disk cache: parse counts after `invalidate` of the in-process globals (a fresh process), one
    changed file, keywords, parser stamp, same-size same-mtime rewrite, damaged and unwritable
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
    `log` and one-call capture.
  - On that copy, `nw ideas --json` from `main` and from the branch are identical, cold and warm.
- **Regression guard:** the existing org and TUI tests pass unchanged at the queue's gates.

## Rollout / migration

No data migration. The cache is created on first use and may be deleted at any time.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual timings recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

_(none)_
