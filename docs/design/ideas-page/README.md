# Ideas page mockup (IDEA-1736, epic SPEC-0711)

Reviewed by the human on 2026-12-27, who asked for a way back from an idea and for state pills; both are in. `template.html` and `mock.js` are the look and behavior, drawn over the
dashboard's own `app.css`. `build.py` adds a data dump and writes one self-contained page. The dump
holds real idea text of every project, so neither it nor the built page is committed.

- An open idea always has a bar with "Back to recent changes" (on a phone "Back to the list"); it stays while the
  text scrolls. Escape does the same.
- Every idea has one round pill with its state, in the list and next to its name: Building, In review, Running tests
  (green), Waiting for IDEA-n (amber outline), Stopped (amber), Spec ready, not queued, Explored, New, Built, Dropped.
  Project tags stay square. A queued idea without a spec is in the In flight tab, not in Open.
- The pills above the list count each state and show only that state when clicked. In flight lists running work first,
  then waiting work.
