# Mockup: landing times, waiting time and order suggestions (IDEA-1792, IDEA-1795, IDEA-1799; epic SPEC-0651)

Not approved yet. It is the real dashboard with small additions; nothing that is there now moves.

- Home: `lands 03:45 to 04:35` on cards and queue rows; `held up 35%` in the status line; `1 better order` next to
  Queued. Each opens a hover with the details; the order one has "Change the order" and "Not this one".
- Run page: `16m of it waiting` next to the total time; its panel lists the causes.
- Roadmap: the landing time after a block's state.

"Held up" leaves out parked time and items waiting their turn behind other work. The order suggestion is example
text; every other number is real. `build.py` patches the dashboard's own files and adds captured data, which holds
idea text of every project, so neither the data nor `built.html` is committed.
