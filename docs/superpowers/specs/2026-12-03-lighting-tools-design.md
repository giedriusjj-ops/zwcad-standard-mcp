# Lighting tools: design

Date: 2026-12-03. Status: approved by the owner on 2026-12-03, with the additions in section 7 (tests first, no new libraries, locked versions, README prerequisites).

## 1. Intent

The people using this server plan lighting. In their drawings a luminaire is a block, and the questions they ask are about luminaires: how many of each type, where, on which layer, in which room, what changed since the last revision, and whether the drawing follows the office's own rules. Today the server can count, rename and replace blocks. This round adds the eight things a lighting planner would otherwise do by hand or in Excel.

The standing priority, stated by the owner, is **accuracy before speed**. A number that looks exact but is not is worse than no number.

## 2. Goals, non-goals, anti-goals

Goals

- Every quantity the server reports can be reconciled: any breakdown (per layer, per room, per revision) adds up to the same total that `count_block_references` gives, and whatever could not be assigned or measured is listed, never dropped.
- Luminaires inside other blocks (rooms pasted as blocks, floors made of room blocks) are treated the same as luminaires placed directly, in every new tool.
- Every tool that changes a drawing or writes a file previews first and acts only after an explicit confirmation, like the existing tools.
- Each tool is checked against ZWCAD 2020 on the disposable copies in `verification/` before it is called done.

Non-goals (not in this round)

- Working out rooms from wall lines, or guessing the room from the nearest room-number label. Both produce numbers that cannot be verified.
- Marking revision differences inside the drawing (clouds, circles).
- Updating a legend table that was drawn earlier; a new table is drawn each time.
- Changing anything inside an external reference (xref). Symbols inside xrefs are still counted, as today, and are shown as a separate subtotal.
- Dynamic-block visibility states; splines and ellipses in length totals.
- Area outlines drawn inside block definitions. Outlines must be placed directly in the drawing; labels and luminaires may be nested.
- Running ZWCAD commands or LISP.

Anti-goals (would make this a failure even if it works)

- A total that silently leaves something out.
- A change to a drawing that was not previewed, or cannot be undone in one step.
- A tool that modifies a drawing it was only asked to read, for example during a comparison.

## 3. What was found in a real drawing and in ZWCAD 2020

Looked at, read-only, in the owner's 43,000-entity drawing:

- Rooms are **not outlined**. Walls are separate lines; almost all closed polylines are small frames around labels. Room names, numbers and areas exist only as text labels. Room types are blocks (one block per room layout) placed many times, also inside floor blocks.
- Circuit labels are multiline texts with formatting codes in front (for example `\A1;1-2`), and most of them sit **inside** the room blocks, together with leader notes (MLEADER).
- There are no table objects; the existing legend is loose lines and text. A legend's own sample symbols are ordinary block references and are counted like real luminaires today.
- Drawing units are millimetres.

The owner confirmed that this is the normal case: the drawings they work on are exports from the architect's software, not drawn by hand in ZWCAD. So room outlines cannot be assumed. Grouping by room block, named by the room-number label inside it, is the main way to count per room; outlines on a layer are the extra for drawings that have them (some exports can include room boundaries as their own layer).

Checked on a disposable copy in ZWCAD 2020 (all worked): length and area of polylines, their corner points and arc segments; reading and changing text, multiline text and leader text inside a block definition; creating a table and filling cells; creating a layer and moving a block reference to it; inserting a block.

## 4. Approaches

**A. One narrow tool per job, on a shared "placements" engine (chosen).** A new internal engine works out the real position of every matching block, including the ones inside other blocks, by following each container and applying its position, rotation, scale and mirroring. Room counts, revision comparison, rule checks and the schedule all read from it. Each job is its own tool with its own preview. Trade-off: the engine is the hard part and must be proven first; after that each tool is small.

**B. Explode a copy and count what is left.** Simple and uses ZWCAD's own logic, but ZWCAD 2020 cannot copy between drawings by script, exploding takes minutes, it needs write access even for a count, and it cannot answer "which room block did this come from". Kept only as the independent check for approach A: the engine's positions must equal the positions in the already exploded verification copy.

**C. A general "run a script" tool.** Rejected: it removes preview, limits and protection against instructions hidden in a drawing.

## 5. The shared engine: block placements

- Input: block name pattern(s), optional layer filter, scope.
- Output: one record per luminaire, direct or nested: block name, world position (x, y), rotation, own layer, effective layer (a nested symbol on layer `0` takes its container's layer), the chain of containers it sits in, and the handle of the top-level reference.
- Handles mirrored and non-uniformly scaled containers, containers inside containers, and references drawn with a flipped normal.
- Reuses the existing resumable scan of block definitions and its cache rules; adds the child's position, rotation, scale and layer to what is remembered. Results carry `complete`; an incomplete result is never presented as a total.
- A block array (MINSERT) stays one reference, as today, and is reported in a `not_expanded` list.
- Every record also carries the chain of handles that leads to it (top-level reference, then each reference inside each container). That chain identifies one placed symbol across calls and across revisions of the same file.
- Records that come from inside an xref are marked, so totals can show them separately and write tools can refuse them.
- **Layer rule, used everywhere:** a filter or rule tests the symbol's effective layer. For a direct reference that is its own layer. For a nested symbol it is its own layer, unless that is `0`, in which case it is the layer of the nearest container that is not on `0`.
- **Acceptance:** on `verification/luminaire-containers.dwg` the engine's 605 + 294 nested positions equal, within 0.01 drawing units, the positions of the direct references in `verification/luminaire-containers-exploded.dwg`.

`list_block_references` gains `include_nested` and returns these records, which removes the current limit that nested blocks cannot be listed.

`count_block_references` is rebuilt on the engine and gains `exclude_layers`, so legend samples can be kept out of a count on purpose and visibly. Its totals without a layer filter must stay exactly what they are today (953 and 366 in the reference drawing). Two things change, both corrections: a `layer` filter now applies to nested symbols by their effective layer (today everything inside a matching container is counted whatever its layer), and `by_layer` now includes nested symbols (today it covers direct references only).

## 6. The tools

Names of parameters are fixed here only where they matter to the user; the rest is left to the builder. All patterns are case-insensitive with `*` and `?`, as in the existing tools. `symbols` below means: one or more block name patterns plus optional layer filters.

### 6.1 `export_block_schedule` (writes a file)

A luminaire schedule as a spreadsheet.

- Rows: one per block name, with direct, nested and total quantity. Optional extra breakdowns as further columns: per layer and per area (uses 6.2).
- Optional `split_by_attributes` with a list of attribute tags (for example a type code): rows are then one per block name and distinct combination of those values, read from every reference, nested included. Without it attributes are not read.
- Optional `descriptions`: a map from block name to a readable text, written as an extra column.
- Output `.xlsx` (default, opens correctly in any Excel language) or `.csv` (UTF-8, `;` or `,` separator). Chosen by the file extension.
- The file must be inside a folder listed in `ZWCAD_MCP_ALLOWED_DIRS`. Preview by default (`dry_run=true` returns the rows and the planned path); writing needs `dry_run=false` and `confirm=true`. An existing file is not overwritten unless `overwrite=true`. The drawing is not changed, so the drawing write switch is not required, as for plotting.
- The sheet ends with a totals row and a note with drawing name, date and whether nested counting was complete. An incomplete nested count refuses to write.

### 6.2 `count_blocks_by_area` (read-only)

Quantities per room or zone. Two exact ways to say what an area is:

1. **Outlines:** closed polylines on a layer the user names (`area_layer`). A luminaire belongs to the outline that contains its insertion point. If outlines overlap, it belongs to the smallest one that contains it. Each outline is named by the text found inside it on `label_layer` (for example the room number), otherwise by its handle. Arc segments in an outline are honoured.
2. **Container blocks:** `group_by="container"` groups by the block the luminaire sits in. Because containers sit inside containers (a room block inside a floor block), the caller names which blocks are rooms with `container_pattern`; without it the immediate parent is used. Results are per room block name (room type) or per placed copy. A placed copy is named by the single text on `label_layer` that lies inside that copy's bounding box; if none or several lie inside, the copy is named by its position and the candidates are listed, never picked silently.

Outlines must be placed directly in the drawing (see non-goals); labels may be direct or nested.

Always returned: an `unassigned` row for luminaires in no area, and a total that equals `count_block_references`. Open polylines found on `area_layer` are listed as skipped, with handles.

### 6.3 `measure_lengths` (read-only)

Total length of lines, polylines and arcs per layer, for cable routes, tracks and LED strips.

- Filter by layer pattern; result per layer: number of objects, length in drawing units and in metres (from the drawing's unit setting; if the drawing has no unit, only drawing units are returned unless the caller states the unit).
- Geometry inside blocks is included, multiplied by how often the block is placed and by its scale. A container with different X and Y scale cannot be measured exactly; it is listed under `not_measured` instead of being estimated.
- Splines and ellipses are counted and listed under `not_measured`.
- Works within a time budget and is resumable (`complete` flag), like nested counting.

### 6.4 `measure_areas` (read-only)

Area and perimeter of each closed polyline on a named layer, using ZWCAD's own area value (exact with arcs), in m², with the label found inside each (as in 6.2) and a total. Reports outlines that lie inside other outlines, so a total is not double-counted without the user knowing, and open polylines as skipped.

### 6.5 `compare_block_placements` (read-only)

What changed between two revisions that are both open in ZWCAD.

- Inputs: the two document names (`before`, `after`), symbols, tolerance (default 1 drawing unit), optional `offset` if one revision was moved.
- Matching: same block name at the same position within tolerance is unchanged. Among the rest, the same handle with the same block name is `moved` (distance reported) when the newer file is an edited copy of the older one. Everything else is `added` or `removed`. A changed layer or rotation at the same position is `changed`.
- Nested luminaires are compared by position through the engine. When a whole container was moved, its luminaires are reported as `moved` and summarised as one line ("container moved, N luminaires"), using the handle chain, not as N removed plus N added.
- Result: exact counts per block name for unchanged, added, removed, moved, changed; lists with coordinates up to `limit`; optional export through the same file rules as 6.1.
- Neither drawing is modified. The drawing that was active before the call is active again afterwards.

### 6.6 `check_block_rules` (read-only) and `fix_block_layers` (changes the drawing)

`check_block_rules` takes a list of rules and reports every violation with handle, position and container:

- `layer`: blocks matching a pattern must be on a given layer (or one of several).
- `duplicates`: two references of the same block at the same position within tolerance. These inflate counts.
- `scale`: a symbol must have scale 1 (catches stretched or resized symbols); mirrored is allowed unless the rule says otherwise.
- `hidden`: symbols on layers that are off or frozen. They are counted but not visible.

`fix_block_layers` moves the references that violate a `layer` rule to the required layer. It can act on direct references, on references inside block definitions, or both (`where`, as in `replace_block_references`), and the preview says how many placed symbols each change affects. A missing target layer is created only with `create_layer=true`. Preview by default; needs the write switch, `dry_run=false` and `confirm=true`; one undo step. Duplicates, scale and hidden symbols are reported only; removing duplicates stays with the existing `delete_entities` and its double confirmation.

### 6.7 `draw_block_legend` (changes the drawing)

Draws a quantity table into the drawing.

- A real ZWCAD table with a title row and one row per block: name, optional description, quantity (the same totals as `count_block_references` with nested included).
- Placed at a point the caller gives. If none is given, the preview proposes a point to the right of the drawing extents and states it; nothing is drawn without a confirmed point.
- Drawn on its own layer (default `MCP-LEGEND`, created if missing), with caller-set text height.
- `include_symbols` (default false) also draws each block next to its row. Those samples are block references on the legend layer; the result says so and says to pass `exclude_layers` when counting later.
- Preview by default; write switch, `dry_run=false`, `confirm=true`; one undo step. Refuses when the nested count is incomplete.

### 6.8 `find_text` (read-only) and `replace_text` (changes the drawing)

Finding and renumbering labels such as circuit numbers and type codes.

- Searches single-line text, multiline text, leader text and block attribute values; in the drawing, inside block definitions, or both.
- Matching is against the visible text, without formatting codes. `match="whole"` (default) matches the entire label, so `1-2` does not hit `11-2` or `1-25`; `match="contains"` and letter-case sensitivity are options. Filter by layer and by container block.
- `find_text` returns exact counts per layer and per container (labels inside a block are multiplied by the number of placed copies) and samples.
- `replace_text` takes a list of pairs and applies them **together**, so swapping `1-1` and `1-2` in one call works. Formatting codes around the text are kept. A label whose match is interrupted by formatting inside it is not changed and is listed under `skipped`.
- Preview by default with old and new text samples and the number of visible labels affected; write switch, `dry_run=false`, `confirm=true`; one undo step.

## 7. Constraints

- Same layering as today: tool, service, adapter, with the fake adapter and unit tests for every tool.
- Reads go through ZWCAD-side filters and raw property reads; long work is budgeted and resumable; results say when they are incomplete.
- **Tests first.** For every behaviour the test is written and seen to fail before the code that makes it pass. Logic that does not need ZWCAD (transforms, inside-an-outline test, matching, text handling, file writing, everything in the service layer through the fake adapter) is unit-tested this way. Code that only runs against ZWCAD is driven by a live check script written before the implementation, with the expected numbers from section 9 in it.
- **No new libraries.** `.xlsx` files are written with Python's standard library (an `.xlsx` is a zip of small XML files), so `openpyxl` is not added.
- **Locked versions.** Every library the server imports, directly or indirectly, is pinned to an exact version with a checksum in `requirements.lock`, and installation refuses anything that does not match. Nothing is downloaded at install time outside that list: no unpinned build tools, no pip upgrade. A unit test guards that the lock stays complete.
- **README** states everything needed to run the server on Windows: the exact Python version the lock was made for, ZWCAD, and the install steps.
- Tool descriptions in plain English, ASCII only.
- Tool count goes from 40 to 50.

## 8. Order of building

Each step is usable on its own and is checked live before the next begins.

1. Placements engine, verified against the exploded copy; `include_nested` listing; `exclude_layers`.
2. `measure_areas`, `count_blocks_by_area`, `measure_lengths`.
3. `export_block_schedule`.
4. `check_block_rules`, `fix_block_layers`.
5. `find_text`, `replace_text`.
6. `draw_block_legend`.
7. `compare_block_placements`.

## 9. How each step is verified

The builder drives ZWCAD 2020 directly, with the write switch on only inside the test script, and only on files under `verification/`. Test drawings that a step needs (outlines, cable routes, a second revision, wrong layers, duplicate symbols) are made as further copies there. The owner's original drawing is opened read-only at most and never written. After each run the copies are closed without saving. A step passes when:

1. Engine: positions equal the exploded copy (section 5); totals equal today's counts.
2. Areas, rooms, lengths: results equal values computed independently from the same test drawing (ZWCAD's own area and length per object, a hand-made fixture with known counts per outline); per-area counts plus `unassigned` equal the total.
3. Schedule: the written file is read back and equals the count result row by row.
4. Rules: a fixture with known violations is reported exactly; after the fix a second check finds none and totals are unchanged.
5. Text: counts before and after a replacement differ by exactly the previewed number; a swap of two labels in one call leaves both totals exchanged; formatting codes are unchanged.
6. Legend: the table's cell values read back equal the count result; counting with `exclude_layers` gives the totals from before the legend was drawn.
7. Comparison: a second revision made by known edits (some added, removed, moved, one container moved) is reported exactly; both files are unmodified afterwards.

## 10. Left to the builder

Parameter names not fixed above, response field names, time budgets, how arcs are handled in the inside-an-outline test, how two documents are read for the comparison, whether table cells or adjacent inserts are used for legend symbols, and the internal shape of the engine's cache.

## 11. Calls made by the author, for the owner to check

- A per-room count needs either outlines drawn directly in the drawing on a layer, or room blocks. Nearest-label guessing is left out.
- A placed room copy gets its room number from the one label inside its bounding box; anything ambiguous is listed, not guessed.
- `.xlsx` by default, written without any extra library.
- The existing count changes in two places when a layer filter or per-layer breakdown is used (section 5); plain totals do not change.
- Symbols inside xrefs stay counted and are shown separately.
- A moved room block is reported as moved luminaires, not as removed plus added.
- Legend symbols are off by default because they would be counted as luminaires.
