# Acceptance test cases on a real machine

## A. Environment and connection

1. ZWCAD not started: `diagnose_cad` returns `CAD_CONNECTION_ERROR`.
2. ZWCAD started but no DWG open: returns `NO_ACTIVE_DOCUMENT`.
3. A version with a different ProgID: switch through the environment variable and connect.
4. CAD closed and reopened: the next call reconnects.
5. Several documents open: `list_documents` and `activate_document` are correct.

## B. Safety policy

1. With the default `ZWCAD_MCP_ALLOW_WRITE=false`, every tool that modifies or saves a drawing refuses to execute.
2. Every write tool that has a `dry_run` parameter defaults to `dry_run=true`. (`save_document` has none; it is gated by `confirm` and `file_path`.)
3. `delete_entities` is refused without both `confirm=true` and `second_confirm=true`.
4. `save_document` is refused without `confirm=true`.
5. A read-only document can be read and queried but not modified.
6. Exceeding the batch limit returns `BATCH_LIMIT_EXCEEDED`.
7. When `ZWCAD_MCP_ALLOWED_DIRS` is not configured, every tool that takes a path returns `PATH_NOT_ALLOWED`.
8. A path outside the allowlist (including UNC paths, `..` escapes, and symbolic links pointing outside) returns `PATH_NOT_ALLOWED`.
9. `open_document` is refused without `confirm=true`.

## C. Layers and objects

1. List layers with their color, linetype, locked and frozen state.
2. Create a new layer.
3. Update an existing layer.
4. Read the objects the user preselected.
5. Query objects by type and layer.
6. Read details for a batch of handles.
7. Change the layer, and set color and linetype to ByLayer, in bulk.
8. Move, copy, rotate, scale and mirror.
9. After a bulk modification, a single Undo reverts it.
10. Deleting objects previews first, then confirms.

## D. Drawing

Verify each one:

- line
- circle
- arc
- lwpolyline
- text
- mtext
- block
- dimension_aligned
- dimension_rotated
- dimension_radial
- dimension_diametric

Every result should return a handle that can be queried again.

## E. Layouts and plotting

1. List Model and all paper layouts.
2. Activate the specified layout correctly.
3. Plot a single PDF using the company's PC3 configuration.
4. Plot several layouts in one batch, with correct file names.
5. When one layout fails to plot, the other layouts continue and a per-item result is returned.
6. After the batch finishes, the originally active layout is restored.

## F. Blocks and title blocks

1. List block definitions.
2. Find block references with attributes across layouts.
3. Return EffectiveName correctly (dynamic blocks need dedicated verification).
4. Read attribute TAGs and text.
5. The dry_run preview shows old and new values.
6. Modify an existing TAG, then read it again to verify.
7. A TAG that does not exist appears in `unmatched_tags`.
8. Modify several title blocks in one batch.
9. Constant attributes, attributes inside XREFs and nested blocks are not modified by mistake.
10. `count_block_references` matches a manual count (for example ZWCAD's BCOUNT) for references placed directly in the drawing.
11. `count_block_references(include_nested=true)`: for a block that is known to sit inside another block, `nested_count` equals the occurrences per container multiplied by the number of containers.
12. On a large drawing a nested count returns `nested_complete=false` first and completes when the same call is repeated.
13. `rename_block`: the preview changes nothing; after execution the old name is gone and the new name has the same direct and nested counts.
14. `replace_block_references` with `where="direct"` and a `layer`: only references on that layer change; position, rotation and layer stay the same; counts move from the old block to the new one by exactly the previewed number.
15. `replace_block_references` with `where="nested"`: `symbols_affected` in the preview equals the change in `nested_count` after execution.
16. Both tools refuse to run without `confirm=true`, and without `ZWCAD_MCP_ALLOW_WRITE=true`. One undo in ZWCAD reverts one run.

## G. Lighting tools

Each case has a script in `tests/live/` that runs it on throwaway copies and prints `MATCH`.

1. Positions (`live_placements.py`): the position of every nested luminaire equals its position in a copy of the drawing where all blocks were exploded, one to one, within 0.01 units.
2. Counts (`live_counts.py`): totals with `include_nested=true` are the same through both counting paths, and the same as before the lighting tools were added.
3. Areas, rooms, lengths (`live_areas.py`): `measure_areas` equals ZWCAD's own area for each outline, including one with an arc side; per-outline counts plus `unassigned` equal the total and equal a count made in the exploded copy; `measure_lengths` equals the sum of ZWCAD's own lengths.
4. Schedule (`live_schedule.py`): the written `.xlsx` and `.csv` are read back and equal `count_block_references` row by row; Excel opens the workbook with the same cells.
5. Rules (`live_rules.py`): planted violations (wrong, off and frozen layers, doubles, resized, stretched, mirrored) are reported exactly; after `fix_block_layers` only the symbol on a locked layer is left, and no total changed.
6. Text (`live_text.py`): planted labels of every kind are found exactly; a swap of two codes in one call exchanges the counts and keeps the formatting codes; a label whose formatting interrupts the code is skipped and reported.
7. Legend (`live_legend.py`): the table's cells read back equal the count; counting with `exclude_layers` gives the totals from before the legend was drawn.
8. Comparison (`live_compare.py`): a second copy with three luminaires added, two deleted, one moved and one room block moved is reported exactly; both drawings and both files are unmodified, and the drawing that was active is active again.
9. Fresh reads (`live_fresh.py`): after a symbol is moved and put on another layer, an outline stretched, a text changed, and a line, a circle and a line inside a block lengthened by hand (nothing added or removed), every tool's next answer shows the edit. The same script checks that a line, a circle, an old-style 2D polyline and a 3D polyline on one layer add up to ZWCAD's own lengths, and that a label inside a block with its own base point names the zone ZWCAD shows it in.
10. Still to do by hand: after one run of `fix_block_layers`, `replace_text` or `draw_block_legend`, one undo in ZWCAD reverts that run.

## H. Large-drawing performance

Choose at least:

- a drawing with 1,000 entities
- a drawing with 10,000 entities
- a drawing with 100,000 entities

Record:

- time taken by audit_drawing
- time taken by query_entities
- time taken to read 200 handles in one batch
- COM memory use and stability

Use the results to decide whether to add SelectionSet filtering, paging cursors and caching.
