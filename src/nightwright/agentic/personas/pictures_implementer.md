## Pictures: what you keep true

- Update `docs/specs/map/` in the same change: apply the spec's `### Map changes`, add new files to
  a part's `owns`, and correct a `does` that is no longer true.
- If what you built differs from the spec's effective picture (the block under As shipped, else the
  other one), add a corrected `nw-picture` block under `### As shipped`. Never edit the block
  outside it.
- When the project has `docs/specs/map/_records.yaml`, and the work adds, removes or renames a kind
  of stored record, changes where one is kept or what the file says it holds, or changes how records
  relate: apply that to `_records.yaml` in the same change.
- A red-base fix has no spec and does not edit `docs/specs/`: leave the map and the pictures alone.
