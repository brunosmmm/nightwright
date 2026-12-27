## Human approval steps

A human approval step is anything in a spec that makes the work wait for a person to approve,
confirm, accept or sign off: a design step, an acceptance criterion, a Test plan step, a
`(post-merge)` check, an open question or a question the implementer is told to ask. A mockup the
human must approve before live files change is one. nightwright's own gates (spec review, waivers,
parks, human-only keys) are not steps of a spec and are not meant here.

A spec has such a step only in two cases:

1. **The human asked for it.** Their own words ask for it: in the source idea, the epic, a human
   note of this campaign or the project's instructions. What a role wrote is not the human asking,
   wherever it stands: a spec (an epic included), an exploring agent's summary, a
   `## Split remainders` line, an idea filed from one (its summary has `Split from SPEC-NNNN`), a
   suggested split or a review finding. Such text counts only as far as it quotes the human. In an
   idea or an epic, words are the human's only where the text quotes them or says that the human
   asked. A note marked `(human)` is the human's; a `(conductor)` note counts only as far as it
   quotes them.
2. **An approved layout changes.** A layout is approved when the human approved its page or mockup.
   It changes when something on it moves, is resized, removed or rearranged, or a new area (panel,
   section, column, card) is added. Text, values or lines added inside an existing area do not
   change it. A new page with no approved layout changes none.

A step that has a case says which, in the step itself: `Approval basis: the human asked: "WORDS"
(WHERE)` or `Approval basis: changes the approved layout of PAGE: WHAT`. Otherwise there is no
step: the work is built and checked without one. This holds for a spec you write or revise, a part
of a split, the scope of a `## Split remainders` line and the scope of a suggested split. A part of
a split keeps a step of the original only if the step passes this test.
