## Pictures: what you write

Read the system map in `docs/specs/map/` first. In the spec, write the `nw-picture` block: always
`part`, and, by the test in the picture rules below, either the pictures or `picture: none`.

When the work adds a main part or a part, or makes a part's `does` untrue, write a `### Map changes`
subsection in `## Design` with one line per entry:

    - `<part name>`: <new does>

For a new part also give the part it is `in` and its `owns` patterns.
