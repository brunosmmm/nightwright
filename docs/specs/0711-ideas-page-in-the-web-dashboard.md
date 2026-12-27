---
id: SPEC-0711
title: "Ideas page in the web dashboard: every idea in full detail"
short_title: "Ideas page"
status: accepted
owner: user
created: 2026-12-26
source_idea: IDEA-1734
parent: none
kind: epic
milestone: "M9: agentic workflow"
tags: [dashboard, ideas]
---

## Context

On 2026-12-26 the human asked for a new dashboard page that shows ideas in full detail, as the
terminal does. Today only `nw tui` (ideas tab) and `nw idea show` give an idea's Summary, questions
and Log. In the browser an idea is a title and a hover card on the roadmap (SPEC-0706), so deciding
what to work on next means leaving the dashboard.

## Goals / Non-goals

**Goals**
- Everything the terminal's ideas tab shows about an idea can be read in the browser.
- An idea can be found by project, by state and by words, among several hundred.
- An idea named anywhere in the dashboard is one click from its full text.
- An idea can be added to the queue from the page.

**Non-goals**
- Editing ideas in the browser (capture, log, summary, retitle, metadata, close, clock). The human
  asked to see them; editing would be its own order.
- Changes to the terminal's ideas tab, or to the layout of the other dashboard pages.

## Decision

One new page over two read-only documents that share their code with the terminal. The data part
does not depend on the look and starts first. The page is built to a mockup the human has approved,
and is not queued before that.

## Architecture / cross-cutting design

- **One source.** Buckets, spec status, queue runs and detail come from the code behind the
  terminal's ideas tab (SPEC-0495, SPEC-0494) and links from the resolver of SPEC-0677. The page
  computes none of them.
- **List and detail are separate documents.** The list carries no bodies. One idea's body is fetched
  when it is opened.
- **No request waits for an org parse**, and the snapshot build does not get slower (SPEC-0705).
- **Org text is data.** It is shown as formatted text and never inserted as HTML.
- **Unknown is explicit**: "no spec yet", "none" or "not recorded", never blank.
- **One queue action.** Adding an idea to the queue is IDEA-1733's action, reused unchanged.
- **The key is the idea id**, and it is the page's address.

## Breakdown / sub-specs

- [ ] existing IDEA-1735 — Data: list, full detail and search documents shared with the terminal
- [ ] existing IDEA-1736 — The page, built to the approved mockup (after IDEA-1735)
- [ ] existing IDEA-1737 — Links from every dashboard page, and add to queue (after IDEA-1736 and
      IDEA-1733)

Sequencing: IDEA-1735 can start at once. IDEA-1736 also waits for the approved mockup. IDEA-1733, the
roadmap's queue action, is a separate order and not a part of this epic.

## Acceptance criteria

- [ ] For one idea of each bucket, the page shows every fact the terminal's detail pane shows, with
      the same values.
- [ ] An idea can be found by project, by bucket and by a word in its Log.
- [ ] An idea id on the main page, the roadmap and a run page opens that idea.
- [ ] An idea without a spec can be added to the queue from the page.
- [ ] The page matches the approved mockup in light and dark, on a desktop and on a phone.

## Test plan

- **Integration tests:** one fixture store with ideas in every bucket, two projects, an epic, a
  queue run and a long Log; the terminal's view model and the page's documents must agree on every
  fact.
- **Manual verification:** compare the live page with the mockup, and the same three ideas in the
  terminal and in the browser.

## Rollout / sequencing

Each child lands alone. The data documents change nothing visible until the page lands.

## Split remainders

None.

## Definition of done

- [ ] All child specs `done`, `superseded` or `rejected`, not all rejected (the linter gates this).
- [ ] Integration test plan executed.
- [ ] Acceptance criteria met; epic body reflects what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
