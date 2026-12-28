## Picture rules

This project puts pictures in specs. A person who directs the product, and does not read code line
by line, opens the spec in the dashboard. A picture may help them see what the work does to the
design of the system. The block holds only the content; the dashboard draws it. The format is shown
below, and the "Picture blocks" section of `docs/specs/SCHEMA.md` says more where the project has
one. The system map is in `docs/specs/map/`.

1. A spec always has `part`: the one main part of the system map the work belongs to.
2. The work deserves a picture if at least one is true:
   - it adds a part with a job of its own (a new module, service, page or store counts; a helper
     or a new option does not);
   - it moves a job from one part to another, or connects parts that did not use each other;
   - it adds a kind of stored record, or changes how records relate;
   - it changes a behavior in which two or more actors depend on each other's order or timing.

   A new file inside a part counts only if it has a job that part did not do before. If none is
   true, the block says `picture: none`. A new rule, limit, wording, layout or speed-up inside one
   part is `none`, however long the spec is.
3. At most two pictures; the second only if it answers a different question.
4. The types are these. If none fits, there is no picture.
   - `design change`: which parts are new, changed or removed, and what they touch. Main parts are
     named exactly as on the map; other parts get a plain name.
   - `stored data`: which records exist and how they relate. Only if how the records relate is the
     point. What a record holds is said in plain words, never as raw field names.
   - `order of events`: who does what, in which order. Only for complex behavior with 2 to 4
     actors where the order or the timing is the point. A person may be an actor. A condition goes
     in the text ("if nobody answers in 10 minutes"), and each of two alternatives starts with
     "if". If every new step has the same one actor, there is no picture.
5. The title states the answer in plain words, at most 70 characters. Not a topic ("Queue flow")
   but what is true ("The spec writer keeps working while nw restarts"). Check it against the
   Non-goals and the exceptions: "every", "always", "now" and "until" are usually too wide.
6. Every fact is in the spec or in the code that was looked at. A picture draws what was built:
   read "As shipped" if the spec has it. Compare each condition or limit in a title or text (free,
   available, own, all, always, only) with the one in the code or the spec: a busy worker is still
   in service, but not free.
7. Every part and step that the work adds or changes is marked. An arrow is a direct call, read or
   write, not a shortcut past a part in between. For each arrow, and each step from one actor to
   another, find the function that does the call, read or write (for unbuilt work, the one the
   spec's Design names). If it belongs to another box of the picture, the arrow goes through that
   box. One thing has one name in both pictures.
8. If the work is off by default, applies only to some cases or is not used yet, a text in the
   picture says so.
9. Names and texts are plain words. A file name appears only in `file`, which may be a folder. No
   colors, sizes or positions: they are errors.

The block stands in the spec's Markdown, fenced with the info string `nw-picture`:

    ```nw-picture
    part: Queue
    picture: none
    ```

    ```nw-picture
    part: Agent runs
    pictures:
      - type: design change
        title: Each agent now gets its own /tmp, removed with the run
        inside: Agent runs            # a main part, or `system` for the whole map
        parts:                        # 3 to 10; only the new or changed ones and what they touch
          - {name: Launcher}
          - {name: Run wrapper, mark: changed, says: "Starts the agent inside it", file: runproc.py}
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
    ```

(The three entries above show the three types; a real block holds at most two.) `mark` is `new`,
`changed` or `removed`.

Limits, in characters: `part`, `inside` and each name at most 40; a link label at most 40 (and 4
words); `says`, `where` and each field at most 60; `file` at most 120. A record has at most 6
`fields`, and a picture at most 20 `links`.
