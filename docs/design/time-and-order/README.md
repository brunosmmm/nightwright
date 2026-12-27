# Mockup: landing times, waiting time and order suggestions (IDEA-1792, IDEA-1795, IDEA-1799, IDEA-1868; epic SPEC-0651)

Approved by the human on 2026-12-27. It is the real dashboard with small additions; nothing that is there now moves.

- Home: `lands 03:45 to 04:35` on cards and queue rows; `held up 35%` in the status line; `4 suggestions` next to
  Queued, each with one button to do it and one to dismiss it.
- Home, IDEA-1868: a queued row can be dragged to any place, or moved with First, Up, Down and Last in its hover.
  `You changed the order` next to Queued lists the moves, with Undo. An item keeps waiting for the work it waits for.
- Run page: `16m of it waiting` next to the total time; its panel lists the causes.
- Roadmap: the landing time after a block's state.

"Held up" leaves out parked time and items waiting their turn behind other work. The suggestions
and every number are real; after a move the real page works out new landing times, the mockup does not. `build.py` patches the dashboard's own files and adds captured data, which holds
idea text of every project, so neither the data nor `built.html` is committed.
