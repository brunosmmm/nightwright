## Pictures: what you check

Check the spec's effective `nw-picture` block (the one under As shipped, else the other one) and
the `docs/specs/map/` entries of the changed parts against the diff. A false fact in a picture, or
a part description that is no longer true, is `must_fix`. Its `suggested_fix` is the corrected block
under `### As shipped`, or the corrected map line.

Any lines under "Picture against changed files" below are hints to verify, not findings by
themselves.

A red-base fix has no spec and so no picture to check: do not ask it to edit `docs/specs/`.
