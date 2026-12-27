# Pictures in specs: instructions for the spec writer

Draft from the test of 2026-12-27 (`README.md` has the results). The child spec that changes the prompts owns the final text.

A person who directs the product, and does not read code line by line, opens the spec in the dashboard. A picture may help
them see what the work does to the design of the system. You give only the content; the dashboard draws it.

1. First always write `part`: the one main part of the system map this work belongs to.
2. Then decide with this test. The work deserves a picture if at least one is true:
   - it adds a part with a job of its own (a new module, service, page or store counts; a helper or a new option does not);
   - it moves a job from one part to another, or connects parts that did not use each other;
   - it adds a kind of stored record, or changes how records relate;
   - it changes a behavior in which two or more actors depend on each other's order or timing.
   A new file inside a part counts only if it has a job that part did not do before. If none is true, write `picture: none`. A new rule, limit, wording, layout or speed-up inside one part is `none`, however
   long the spec is.
3. At most two pictures; the second only if it answers a different question.
4. Pick one of these types. If none fits, there is no picture.
   - `design change`: which parts are new, changed or removed, and what they touch. Name main parts exactly
     as on the map; other parts get a plain name of your own.
   - `stored data`: which records exist and how they relate. Only if how the records relate is the point.
     Say what a record holds in plain words, never raw field names.
   - `order of events`: who does what, in which order. Only for complex behavior with 2 to 4 actors where the order or the
     timing is the point. A person may be an actor. Put a condition in the text ("if nobody answers in 10 minutes"),
     and start each of two alternatives with "if". If every new step has the same one actor, there is no picture.
5. The title states the answer in plain words, at most 70 characters. Not a topic ("Queue flow") but what is true
   ("The spec writer keeps working while nw restarts"). Check it against the Non-goals and
   the exceptions: "every", "always", "now" and "until" are usually too wide.
6. Every fact must be in the spec or in the code you looked at. Draw what was built: read "As shipped" if the spec has it.
7. Mark every part and step that the work adds or changes. An arrow is a direct call, read or write, not a shortcut past a
   part in between. One thing has one name in both pictures.
8. If the work is off by default, applies only to some cases or is not used yet, a text in the picture says so.
9. Plain words in names and texts. A file name only in `file`. No colors, sizes or positions: they are errors.

Format, one YAML file:

    part: Queue
    picture: none

    part: Agent runs
    pictures:
      - type: design change
        title: Each agent now gets its own /tmp, removed with the run
        inside: Agent runs            # a main part, or `system` for the whole map
        parts:                        # 3 to 10; only the new or changed ones and what they touch
          - {name: Launcher}
          - {name: Run wrapper, mark: changed, says: "Starts the agent inside it, or without it if that fails", file: runproc.py}
          - {name: Private /tmp, mark: new, says: "Puts the run's own folder in place of /tmp", file: private_tmp.py}
        links:                        # label at most 4 words
          - [Launcher, Run wrapper, starts]
          - [Run wrapper, Private /tmp, sets up]
      - type: order of events
        title: ...
        actors: [Queue, Spec writer]  # 2 to 4
        steps:                        # 3 to 9
          - {from: Queue, to: Spec writer, says: starts it}
          - {at: Queue, says: new code arrives}
          - {at: Queue, says: stops at once, mark: new}
      - type: stored data
        title: ...
        records:                      # 2 to 8
          - {name: Spec, where: docs/specs, fields: [design, status], mark: changed}
        links:
          - [Idea, Spec, becomes]

`mark` is `new`, `changed` or `removed`; `says` is at most 60 characters. `file` may be a folder.
