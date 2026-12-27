---
id: SPEC-0785
title: "Architecture and design pictures in specs and ideas"
short_title: "Pictures in specs"
status: accepted
owner: user
created: 2026-12-27
source_idea: IDEA-1891
parent: none
kind: epic
milestone: "M9: agentic workflow"
tags: [specs, dashboard, architecture]
---

## Context

On 2026-12-27 the human asked for diagrams in specs and ideas that the dashboard draws itself, so that opening an idea shows
what it does to the design and not only text. They set three limits: a small set of standard types, mostly architecture and
design (behavior only when a spec changes complex behavior), and an amount that does not drown the page. No spec has a
drawable diagram today, and nothing describes the system's parts in one place.

A mockup and a test came first (`docs/design/spec-pictures/README.md`). In the test 16 specs got pictures from agents that
had not seen the mockup: the amount was right, the look was uniform, but no spec's pictures were free of corrections. A
replay of 60 days of merges showed that a check listing every file would stop one item in four, mostly for bookkeeping.

## Goals / Non-goals

**Goals**
- A reader who directs the product sees what a spec changes in the design, in a picture that always looks the same.
- Most specs show no picture, only which part they belong to.
- Each project can keep a map of its parts that stays true as the project changes.

**Non-goals**
- Pictures for specs accepted before this epic.
- Free-form diagrams, Mermaid, or any styling by the author.
- Screen mockups as a picture type: they are images or HTML files and need their own design.
- A map for a project whose human has not asked for one.

## Decision

An agent writes the content of a picture as a short YAML block; the dashboard places the boxes and draws them. Nothing drawn
is stored. Mermaid was considered and left out: it adds about 2.6 MB to the page, needs an exception in the dashboard's
content security policy, and lets each author restyle a picture.

A program checks what a program can: the format, and big gaps in the map. Whether a picture is true and needed, and whether a
part's description still holds, is judged by the reviewers that already read the spec and the code.

## Architecture / cross-cutting design

- **Three types**: design change, stored data, order of events. A new type needs a spec.
- **At most two pictures per spec.** The page shows the first; the second is closed until clicked. No picture means no empty
  box on the page.
- **Where it lives.** A spec's picture is a block in that spec's text, so it is reviewed, locked and exported with it; a
  corrected one goes under As shipped. An idea's sketch is in the idea's entry in the org file. The map is small text files
  in the project's own repo next to its specs, one per part, with file patterns and not file lists.
- **The author gives no positions, sizes or colors.** They are errors.
- **Author text is data.** It is shown as text and never inserted as HTML; the content security policy does not change.
- **The map check fails only on** an entry that points to nothing, a new folder, or a new file of 400 or more lines that no
  part covers. It judges an item only on files that item changed and runs with the first tests, so the implementer fixes it
  in the same change. Everything smaller is listed on the map as not placed yet.
- **Optional.** A project without a map, and a spec without a block, work as before.

## Breakdown / sub-specs

- [ ] existing IDEA-1892 — The block in the spec text, its reader and its check (project: Meta-Tools)
- [ ] existing IDEA-1893 — nightwright's system map and the map check (project: Meta-Tools)
- [ ] existing IDEA-1894 — The dashboard draws pictures and the system map, built to the mockup (after IDEA-1892, IDEA-1893
      and IDEA-1736) (project: Meta-Tools)
- [ ] existing IDEA-1895 — Agents write, check and correct the pictures; the test is repeated through the normal steps
      (after IDEA-1892 and IDEA-1893) (project: Meta-Tools)
- [ ] existing IDEA-1896 — System map for boardwright (after the four above) (project: boardwright)

Sequencing: IDEA-1892 and IDEA-1893 can run side by side. IDEA-1894 and IDEA-1895 follow, side by side.

## Acceptance criteria

- [ ] A new spec that changes the design shows its picture on the ideas page, and one that does not shows only its part.
- [ ] Every picture on the page is one of the three types and has the same look, in light and dark, on a desktop and a phone.
- [ ] The system map shows nightwright's parts, and each part opens to what is inside it and the work in progress there.
- [ ] An item that adds a large unplaced file is sent back with the first tests, and one that adds a small file is not.
- [ ] In a repeat of the test through the normal spec and review steps, at least 8 of 10 specs with pictures need no
      correction after review.
- [ ] boardwright has its own map, shown the same way.

## Test plan

- **Integration tests:** one fixture project with a map and specs that hold each type, two pictures, no picture, no block and
  a broken block; the check, the dashboard's data and the page must agree. A fixture project without a map behaves as today.
- **Manual verification:** compare the live page with the mockup. Repeat the 2026-12-27 test with new specs and a separate
  fact check, and record the counts here.

## Rollout / sequencing

Each child lands alone. Until IDEA-1895 lands no agent is told to write pictures, so nothing changes for running work.

## Split remainders

None.

## Definition of done

- [ ] All child specs `done`, `superseded` or `rejected`, not all rejected (the linter gates this).
- [ ] Integration test plan executed.
- [ ] Acceptance criteria met; epic body reflects what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
