---
id: SPEC-0687
title: "Fast nw commands and watchers: parse once, read what changed, load on demand"
status: in-progress
owner: user
created: 2026-12-26
source_idea: IDEA-1688
tags: [performance, cli]
parent: none
---

## Context

Measured 2026-12-26 (8 cpus, load 16 to 22): `nw idea search roadmap` took 25 to 70 s,
`nw queue events --follow` used 54 to 67% of a cpu and `nw herdr watch` 61%, and every command
paid about 0.8 s of startup. Profiles showed the same work repeated: spec frontmatter parsed
once per epic with the pure Python YAML loader; an org archive read and split once per idea;
orgparse rescanning earlier nodes for every parent lookup and backtracking on long headings; a
92 MB events log parsed twice on every 2 s poll, and every campaign ledger with it.

## Goals / Non-goals

**Goals** (targets at normal load): `idea search` under 3 s, `queue status` under 1 s, startup
under 0.4 s, each follower under 5% of a cpu when idle. Output does not change. No cache serves
stale data after a file changes.

**Non-goals**
- A cache kept on disk between commands.
- A change to the gate, close, worker or affected-test code.

## Decision

Keep the file formats. Cache in memory, keyed by the text itself or by the file's stat
signature, read only the new lines of the events log, use libyaml where it is safe, fix the
three orgparse hot spots, and import the agentic commands only when one is looked up.

## Design

- `specmeta.load_yaml`: libyaml's `CSafeLoader` when present, only for text whose nesting is
  bounded (libyaml recurses in C and deep input would kill the process) and without tabs
  (libyaml accepts some that PyYAML rejects). A libyaml error is run again through the pure
  loader, so errors are unchanged. Used for frontmatter, config, profiles and personas.
- `specmeta.split_frontmatter`: one parse per distinct frontmatter text; each caller gets a copy.
- `explore._file_lines`: an org file is split again only when its stat signature changes.
- `org`: cached parent table for orgparse; no timestamp search on a line without `<` or `[`;
  tag cookies split in linear time.
- `events`: a per-process line index of `events.jsonl` (offset, id, type). Only appended lines
  are parsed. A shrunk, replaced or rewritten file is indexed again. `_project` reads a ledger
  again only when its stat signature changed or the projector file lost track of it.
- `store.list_campaigns`: filters before it copies a cached state.
- `cli`: the root and `projects` command tables import `agentic.cli` on the first lookup of a
  name they do not hold, or when all names are listed.

## Alternatives considered

- **A disk cache of parsed specs and org tasks** - faster one-shot commands, but it can serve
  stale data across processes and needs invalidation on every writer.
- **Longer poll intervals** - delays wakes and hides the cost.
- **Cache parsed events in memory** - hundreds of MB in each follower.

## Acceptance criteria

- [x] `load_yaml` gives the pure loader's result and errors; deep nesting does not crash.
- [x] Tests bound the parses and reads: frontmatter, org files, events lines, ledgers.
- [x] A changed, truncated or rewritten file is seen.
- [x] `nw idea --help` imports no agentic queue module.
- [ ] `idea search` under 3 s (measured 3.3 to 5 s at load 18 to 22).
- [ ] `queue status` under 1 s (2.2 to 2.8 s at load 20, see below).
- [ ] Startup under 0.4 s (measured 0.65 to 1.0 s real, 0.47 s cpu at load 21).
- [x] An idle events follower poll costs about 0.1 cpu-s (5% of a cpu at load 18 to 21).
- [ ] An idle `herdr watch` under 5% (measured in-process: about 8% at load 18).

## Test plan

- **Automated tests:** `tests/test_speed_caches.py` (equal answers, invalidation, counted work)
  and `tests/test_agentic_watch_idle_cost.py`.
- **Manual verification:** timed old and new code alternately on the real data; followers on a
  scratch copy of the agentic directory (live processes untouched).
- **Regression guard:** the affected tests with guards on the worker box.

## As shipped

Before and after, same machine, alternating, load 16 to 22 (real seconds):

| What | Before | After |
| --- | --- | --- |
| `idea search roadmap` | 29 to 70 | 3.3 to 5.0 |
| `queue status` (cpu-s) | 2.0 (2.8 to 3.4 real) | 1.6 (2.2 to 2.8 real) |
| `idea show` | 36 to 39 | 3.4 to 5.3 |
| `idea search --json` | 38 | 4.2 |
| task load of the whole org corpus | 21 to 25 | 2.6 |
| `idea --help` | 1.5 to 1.8 | 0.65 to 1.0 |
| events follower poll, cpu-s | about 11 | 0.1 (first poll 7) |
| `herdr watch` poll and push, cpu-s | not measured | 0.09 and 0.4 |

Not done:

- `queue status` stays at about 1.6 cpu-s. It needs the whole agentic import (about half) and
  reads all 476 `state.json` files; going below 1 s needs an on-disk index or an archive of
  terminal campaigns.
- `nw queue run` was not measured: its tick acts on the queue. It gains from the events index.
- The worktree venv has no libyaml, so tests there use the pure loader.

## Rollout / migration

No data change. Long-lived followers pick the code up through their code watch (SPEC-0231);
`nw queue run` re-executes itself.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed.
- [ ] No regressions.
- [x] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated.
