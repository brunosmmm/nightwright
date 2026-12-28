## Pictures: what you write

Read the system map in `docs/specs/map/` first. In the spec, write the `nw-picture` block: always
`part`, and, by the test in the picture rules below, either the pictures or `picture: none`.

When the work adds a main part or a part, or makes a part's `does` untrue, write a `### Map changes`
subsection in `## Design` with one line per entry:

    - `<part name>`: <new does>

For a new part also give the part it is `in` and its `owns` patterns.

When the project has `docs/specs/map/_records.yaml`: work that adds, removes or renames a kind of
stored record, changes where one is kept or what `_records.yaml` says it holds, or changes how
records relate, writes the change under `### Map changes`.
