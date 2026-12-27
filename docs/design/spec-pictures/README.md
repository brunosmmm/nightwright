# Mockup: architecture and design pictures in ideas and specs

Approved by the human on 2026-12-27; the epic is SPEC-0785 (IDEA-1891). It is the Ideas page mockup (`docs/design/ideas-page`) with
pictures added; `build.py` patches that page and changes nothing else in it.

- `pictures.js` is content only: names, places on a grid, connections. An author cannot set a color, a size or a style.
- `pictures-draw.js` and `pictures.css` are the one look: blue is what this work adds or changes, square corners are
  stored data, a pale outline is something outside.

How much is shown:

1. Every idea can say which part of the system it belongs to, in one line. Most ideas show nothing more.
2. An idea that changes the design shows one picture: the parts whose job changes, marked, and what they touch.
3. An idea that changes complex behavior shows the order of events. A second picture is allowed; it starts closed.
4. The system map, the inside of a part and the stored data are one click away and never on the idea itself.

The maps are hand-picked main connections, checked against the imports in the code on 2026-12-27: drawing every import
makes every part depend on every other. Built pages hold real idea text, so `built.html` is not committed.

## Pictures written by agents

`agent_pictures.py` turns pictures that agents wrote as YAML into the page's data, and `layout.py` places the boxes, because
the authors give no positions. The header link "pictures by agents" shows them uncorrected, each with the result of a
separate fact check (`checked.json` beside the output file).

    python3 agent_pictures.py AGENTS.js DATA.json NNNN.yaml ...
    python3 build.py DATA.json SCREEN.jpg built.html AGENTS.js

### What the test of 2026-12-27 showed

Sixteen specs by agents that had not seen this folder: nine got a picture (13 pictures), seven got none. A separate agent
agreed with six of the seven and called one debatable. Of 195 facts, 173 were right, 15 gave a wrong idea and 7 were wrong;
none of the nine specs came through without a correction, and two pictures were not needed. Common errors: titles that claim too
much, missing marks, wrong files, and leaving out "off by default" or "not used yet". `writer-rules.md` has the rules with
those lessons in them. The improved rules have not been tested.

A replay of the map check on 60 days of queue work (397 items): listing files one by one would have failed 101 items, patterns
52. Failing only on an unmatched new file of 400 or more lines would have failed 24 of 317 campaigns and caught 10 of 13
merges judged to be real design changes. No file check sees a job that moves inside existing files.
