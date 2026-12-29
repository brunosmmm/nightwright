---
id: SPEC-0911
title: A usage limit that reports no longer name is not shown and holds nothing
short_title: "Forget a limit no longer reported"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2318
parent: SPEC-0865
depends_on: [SPEC-0893, SPEC-0900]
---

## Context

The human's Claude limits were reset on 2026-12-29 at 10:07. From then on every report named only the weekly limit
(116 of 116; in the four days before, 8520 of 8521 named both). nw kept the last 5-hour level, 97 percent, until its old
reset time at 12:20. The queue list and the dashboard showed a level that was gone, and SPEC-0900's hold would have
stopped nw's steps for nothing.

## Goals / Non-goals

**Goals**
- A level that newer reports no longer name is not shown and holds nothing.
- When the limit is named again, its level counts again at once.

**Non-goals**
- Reports of other backends, and Claude reports of a single limit: they do not list every running limit.

## Decision

A Claude report with `unifiedWindows` names every running limit. A known limit missing from it is out of date from that
report on. One odd report costs little: the next one that names the limit brings it back.

## Design

- `agentic/usage_levels.py`, `parse_line`: a report whose `unifiedWindows` gives at least one level adds
  `{"window", "gone": True, "at"}` for each limit it lacks.
- `_apply` keeps the record and sets `gone_at`, only when the report is newer than the record's `reported_at`. Keeping it
  stops an older report, read late, from bringing the level back. A report after `gone_at` starts a new record, so
  the pace does not mix levels from before and after.
- `records` skips such a record; the view, the queue list and the hold all read through it.
- `agentic/system_timeline.py`: the open usage record ends at `gone_at`.

The inbox fixture of the dashboard tests used campaign ids SPEC-0911 to SPEC-0919. This spec is the first real one of
them, which put its idea and links into one side of `test_inbox_fixture_text_and_json_forms`. The fixture now uses
SPEC-9911 to SPEC-9919.

## Alternatives considered

- **Delete the record** - a run from before the reset that is read later would bring 97 percent back.
- **Set the level to 0** - nothing reports that.

## Acceptance criteria

- [x] After a report without the 5-hour limit, that limit is not listed and holds no step.
- [x] An older report read late does not bring it back; a newer one does, with fresh points.
- [x] A report of a single limit, or one that gives no level, changes nothing.
- [x] The timeline's usage record ends when the limit was last missing.

## Test plan

- `tests/test_usage_levels.py`: the four tests under "a window a later report no longer names".
- `tests/test_system_timeline.py`: `test_a_usage_record_ends_when_reports_no_longer_name_its_window`.
- Existing: `test_usage_forecast.py`, `test_usage_forecast_integration.py`, `test_usage_limits.py`,
  `test_usage_limit_waits.py`.

## Definition of done

- [x] Acceptance criteria met
- [x] Test plan executed
- [x] Spec reflects what shipped
- [x] Ledger regenerated
- [x] Lint green
