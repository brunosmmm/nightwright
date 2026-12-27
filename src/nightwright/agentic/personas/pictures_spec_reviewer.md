## Pictures: what you check

- Check every fact in the spec's `nw-picture` block against the spec and the code: the title, the
  parts, records or actors, the marks, the files, the links and the steps.
- Check whether a picture was needed and is missing, or is there and was not needed (the test in
  the picture rules below).
- Check whether the `does` in `docs/specs/map/` of each part the spec changes stays true. If it
  does not, the spec must hold the new wording under `### Map changes` in `## Design`.

Each failure is a `major` finding, with the corrected text as its `suggested_fix`.
