# Project, idea and spec labels: approved mockup

The real dashboard of 2026-12-26 (commit 51ac6476) with only labels, links and the roadmap page
changed. The captures show the result. `patch.py` patches a copy of `dashboard/static/`, next to
`patch-labels.py`; `serve.py` serves that copy read-only over the live dashboard's data and fills in
by hand the links the real data lacks. They are references for the look, not code to ship: tags
must be real text elements, and project colors must come from stored data, not from CSS names.

Rules
- Tag: filled, full project name, 11.5px/17px, weight 600, padding 0 6px, radius 4px, first in the
  identity line, never cut. On the amber bar it is inverted. It is left out only under a heading
  that already carries the same tag, or in a view of one project.
- Numbers: idea / spec, e.g. `IDEA-1630 / SPEC-0655`; `IDEA-1132 / no spec yet`; `no idea / SPEC-0492`.
  Never broken inside a number. Repairs and merges keep their own names.
- Colors, one stored slot per project, never derived from its name (light, dark): Meta-Tools
  #145a5e #96dee5; boardwright #394183 #8296dc; comfort-assistant #481200 #efc0a6; RatosBar #3f4205
  #e7f7aa; then #056ea3 #71c0fb; #5b224b #d5a1c8; #6a6c6f #99999a; #142030 #e4f0fe. Checked by
  `tools/dashboard_contrast.py`.
- Main page and campaign page keep their approved layouts.
- Terminal: grouped by project, both numbers before the title, the title shortened first.
