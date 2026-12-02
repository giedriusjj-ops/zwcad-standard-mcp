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

## G. Large-drawing performance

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
