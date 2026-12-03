# Lighting Tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add ten tools for lighting work (schedule export, per-room counts, lengths, areas, revision comparison, rule checks and layer fix, legend table, text find and replace) on one shared engine that knows the real position of every block, nested ones included.

**Architecture:** Pure Python modules hold all logic that does not need ZWCAD (transforms, expansion of nested blocks, inside-an-outline test, comparison, rules, label text handling, spreadsheet writing) and are developed test-first. The adapters only supply raw data (`CadAdapter` gets a few new methods, implemented in `com.py` for ZWCAD and `fake.py` for tests). A new `LightingService` combines them; `tools/lighting_tools.py` exposes it.

**Tech Stack:** Python 3.13, `mcp` 1.30.0, `pydantic` 2.14.4, `pywin32` 312, standard library only for everything new.

**Spec:** `docs/superpowers/specs/2026-12-03-lighting-tools-design.md`

## Global Constraints

- Tests first: every behaviour gets a failing test before its code. ZWCAD-only code gets a live check script in `tests/live/` written before the implementation, with the expected numbers in it.
- No new libraries. `requirements.lock` must not change; `tests/test_dependency_lock.py` stays green.
- Every breakdown adds up to the total of `count_block_references`; anything unassigned, unmeasured or skipped is listed in the result.
- An incomplete scan is never presented as a total; tools that write (file or drawing) refuse while a scan is incomplete.
- Tools that change the drawing: preview by default (`dry_run=true`), need `ZWCAD_MCP_ALLOW_WRITE=true`, `dry_run=false` and `confirm=true`, run inside one undo group, call `_ensure_write()`.
- Tools that write a file: path inside `ZWCAD_MCP_ALLOWED_DIRS`, preview by default, `confirm=true`, no overwrite unless `overwrite=true`; the drawing write switch is not required.
- Patterns are case-insensitive with `*` and `?`. Tool descriptions are plain English, ASCII only.
- Live checks run only on files under `verification/`; the owner's original drawing is never written; copies are closed without saving.
- Nothing is committed or pushed unless the owner asks.

## Review Focus

1. A container that is mirrored, rotated, scaled or drawn with a flipped normal: positions of its luminaires must still be right (Task 1, Task 3).
2. Block definitions that contain each other in a circle: expansion must end and report, not hang (Task 2).
3. A nested symbol on layer `0` inside containers that are themselves on layer `0` at every level: effective layer is `0`, not an error (Task 2).
4. Non-ASCII text: Lithuanian letters in block names, layer names, labels and file paths must survive `.xlsx`, `.csv` and text replacement unchanged (Task 7, Task 10).
5. A point exactly on an outline's edge, and outlines with arc segments: the inside test must be deterministic and counted once (Task 5).
6. A label whose formatting codes interrupt the matched text: skipped and reported, never half-replaced (Task 10).
7. Zero matches everywhere: every tool returns an empty, successful, reconciled result instead of failing (each task).

## File Structure

| File | Responsibility |
|---|---|
| `src/zwcad_standard_mcp/geometry.py` (new) | `Affine` transform, inside-an-outline test, outline area and length, box test |
| `src/zwcad_standard_mcp/placements.py` (new) | `Reference`, `Definition`, `Placement`; `expand_placements`; `relevant_blocks` |
| `src/zwcad_standard_mcp/areas.py` (new) | assigning placements and labels to outlines or containers |
| `src/zwcad_standard_mcp/spreadsheet.py` (new) | `write_xlsx`, `write_csv` |
| `src/zwcad_standard_mcp/block_rules.py` (new) | evaluating layer, duplicate, scale and hidden rules |
| `src/zwcad_standard_mcp/text_labels.py` (new) | visible text of a label, matching, replacement that keeps formatting |
| `src/zwcad_standard_mcp/revision_compare.py` (new) | matching two sets of placements |
| `src/zwcad_standard_mcp/services/lighting_service.py` (new) | the ten tools' behaviour |
| `src/zwcad_standard_mcp/tools/lighting_tools.py` (new) | MCP tool definitions; registered in `tools/register.py` |
| `src/zwcad_standard_mcp/adapters/base.py`, `com.py`, `fake.py` | new raw-data methods listed per task |
| `src/zwcad_standard_mcp/services/cad_service.py`, `tools/block_tools.py` | `count_block_references` and `list_block_references` use the engine |
| `tests/test_geometry.py`, `test_placements.py`, `test_areas.py`, `test_spreadsheet.py`, `test_block_rules.py`, `test_text_labels.py`, `test_revision_compare.py`, `test_lighting_service.py` (new) | unit tests |
| `tests/live/live_*.py` (new) | live checks against ZWCAD, one per step; not collected by pytest |

---

## Step 1 of the spec: the placements engine

### Task 1: `geometry.Affine`

**Files:** Create `src/zwcad_standard_mcp/geometry.py`, `tests/test_geometry.py`.

**Produces:**

```python
Point = tuple[float, float, float]

@dataclass(frozen=True)
class Affine:
    @staticmethod
    def identity() -> "Affine": ...
    @staticmethod
    def insert(insertion: Point, scale: Point = (1, 1, 1), rotation: float = 0.0,
               normal: Point = (0, 0, 1), base: Point = (0, 0, 0)) -> "Affine": ...
    def then(self, inner: "Affine") -> "Affine": ...   # self applied after inner
    def apply(self, point: Point) -> Point: ...
    @property
    def x_axis_angle(self) -> float: ...               # radians, 0 <= a < 2*pi
    @property
    def mirrored(self) -> bool: ...                    # negative determinant in the XY plane
    @property
    def uniform_scale(self) -> float | None: ...       # None when X and Y scale differ
```

`insert` builds the transform of one block reference: move `base` to the origin, scale, rotate by `rotation` about Z, turn into the coordinate system given by `normal` (AutoCAD arbitrary-axis rule), move to `insertion`. `insertion` is in world coordinates, as COM reports it.

- [ ] Write failing tests: identity keeps a point; translation; rotation by 90 degrees maps (1,0,0) to (0,1,0); scale (2,3,1); base point is subtracted first; `Affine.insert((10,0,0)).then(Affine.insert((1,2,0)))` maps (0,0,0) to (11,2,0); a container rotated 90 degrees at (100,0,0) holding a child at (10,0,0) puts it at (100,10,0); X scale -1 gives `mirrored is True`; normal (0,0,-1) with rotation 0 maps (1,0,0) to (-1,0,0) relative to the insertion; `uniform_scale` is 2.0 for (2,2,1), also for (-2,2,1), and `None` for (2,3,1). All comparisons with `pytest.approx(abs=1e-9)`.
- [ ] Run: `pytest tests/test_geometry.py -q` — fails on import.
- [ ] Implement.
- [ ] Run again — passes.

### Task 2: `placements.expand_placements`

**Files:** Create `src/zwcad_standard_mcp/placements.py`, `tests/test_placements.py`.

**Consumes:** `geometry.Affine`.

**Produces:**

```python
@dataclass(frozen=True)
class Reference:
    handle: str
    name: str
    layer: str
    insertion: Point = (0.0, 0.0, 0.0)
    scale: Point = (1.0, 1.0, 1.0)
    rotation: float = 0.0
    normal: Point = (0.0, 0.0, 1.0)
    layout: str = "Model"
    is_array: bool = False

@dataclass(frozen=True)
class Definition:
    name: str
    origin: Point = (0.0, 0.0, 0.0)
    is_xref: bool = False
    references: tuple[Reference, ...] = ()

@dataclass(frozen=True)
class Placement:
    block_name: str
    position: Point
    rotation: float
    mirrored: bool
    scale: float | None
    layer: str
    effective_layer: str
    containers: tuple[str, ...]      # outermost first; empty for a direct reference
    handles: tuple[str, ...]         # top-level handle first, own handle last
    layout: str
    in_xref: bool
    @property
    def depth(self) -> int: ...      # len(containers)
    @property
    def key(self) -> str: ...        # "/".join(handles)

def relevant_blocks(children: Mapping[str, Iterable[str]], wanted: Callable[[str], bool]) -> set[str]: ...
def expand_placements(top: Iterable[Reference], definitions: Mapping[str, Definition],
                      wanted: Callable[[str], bool]) -> tuple[list[Placement], list[dict]]: ...
```

`expand_placements` returns the placements whose block name satisfies `wanted`, and a `not_expanded` list of `{"handle", "block_name", "reason"}` for block arrays (`"array"`) and circular definitions (`"circular"`). Block names compare case-insensitively when looked up in `definitions`. Effective layer: own layer unless it is `0`; then the layer of the nearest container reference that is not on `0`; `0` if all are.

- [ ] Write failing tests on one fixture: top-level `LUM-A` at (5,5) on `LIGHT`; `ROOM` (holding `LUM-A` at (1,0) on layer `0`, `LUM-A` at (0,2) on `LIGHT`, and `SET` at (10,0) on `0`) placed at (100,0) on layer `ROOMS` and again at (200,0) rotated 90 degrees on layer `0`; `SET` holds `LUM-B` at (0,1) on `0`. Assert: 5 `LUM-A` placements with positions (5,5), (101,0), (100,2), (200,1), (198,0); effective layers `LIGHT`, `ROOMS`, `LIGHT`, `0`, `LIGHT`; `LUM-B` positions (110,1) and (199,10) with `containers == ("ROOM", "SET")` and three handles each; depth 0, 1 and 2; a definition with `origin=(1,1,0)` shifts its children by (-1,-1); a mirrored container gives `mirrored is True`; `is_xref` container marks its children `in_xref`; `A` containing `B` containing `A` returns without recursion error and reports `circular`; an `is_array` reference is one placement plus a `not_expanded` entry with reason `array`; unknown block name in `definitions` yields the direct placement only; `relevant_blocks` for wanted `LUM-B` returns `{"LUM-B", "SET", "ROOM"}`.
- [ ] Run: `pytest tests/test_placements.py -q` — fails on import.
- [ ] Implement.
- [ ] Run again — passes.

### Task 3: adapters supply the engine's raw data

**Files:** Modify `adapters/base.py`, `adapters/fake.py`, `adapters/com.py`; create `tests/live/live_placements.py`; extend `tests/test_blocks.py`.

**Produces (abstract in `CadAdapter`):**

```python
def block_placement_sources(self, scope: str, name_patterns: list[str]) -> dict:
    """{"top": list[Reference], "definitions": dict[str, Definition], "complete": bool,
        "definitions_scanned": int}"""
```

Only what the patterns need is returned: top-level references whose block matches or contains a match, and for each such container its matching or containing child references. An empty pattern list means every block.

Fake adapter: new attribute `block_contents: dict[str, list[dict]]` (child references with `handle`, `block_name`, `layer`, `insertion_point`, optional `scale`, `rotation`, `normal`) and optional `origin`, `scale`, `rotation`, `normal` on block reference entities. A container listed only in `nested_blocks` gets synthetic children at the origin, so existing tests keep working. `rename_block` and `replace_block_references` keep `block_contents` in step.

ZWCAD adapter, in this order so cost stays low on large drawings:
1. Names of all top-level references (existing fast path) and the definition graph (existing resumable scan, now remembering each child reference's handle and name, not only a count).
2. `relevant_blocks` decides which names matter.
3. Geometry (insertion, scale, rotation, normal, layer) is read only for relevant top-level references, selected by name through a selection set, and for relevant children, through their handles; both cached under the existing cache rules. Definition `Origin` and xref flag are read for relevant definitions.
4. The 50 second budget applies; `complete` is false until everything relevant was read, and the next call continues.

- [ ] Write the live check `tests/live/live_placements.py VERIFICATION_DIR` first: on `luminaire-containers.dwg` collect nested placements of `392 - LIGHT` and `spot light symbol` (repeat the call until `complete`); on `luminaire-containers-exploded.dwg` collect the direct placements of the same names; assert 605 and 294 on both sides and that every position has a partner within 0.01 units (one-to-one). Print `MATCH` or the first ten mismatches. It must refuse to run if the active document is not one of the two copies.
- [ ] Write failing fake-adapter tests in `tests/test_blocks.py`: `block_placement_sources("all_layouts", ["LUM-A"])` returns only the `LUM-A` and `ROOM-GROUP` top-level references and a `ROOM-GROUP` definition with 3 `LUM-A` children; after `rename_block("LUM-A", "LUM-SV")` the children are named `LUM-SV`.
- [ ] Implement fake, run unit tests.
- [ ] Implement ZWCAD adapter, run the live check until `MATCH`.

### Task 4: counts and listing on the engine

**Files:** Create `services/lighting_service.py` (helper only for now), modify `services/cad_service.py`, `tools/block_tools.py`, `adapters/*`; extend `tests/test_blocks.py`; create `tests/live/live_counts.py`.

**Produces:**

```python
def collect_placements(adapter: CadAdapter, scope: str, name_patterns: list[str],
                       layer: str | None = None,
                       exclude_layers: list[str] | None = None) -> dict:
    """{"placements": list[Placement], "complete": bool, "not_expanded": list[dict],
        "excluded": int, "definitions_scanned": int}"""
```

`layer` and `exclude_layers` test the effective layer. `count_block_references` gains `exclude_layers: list[str] | None`; with `include_nested=true` and any of `layer`, `by_layer`, `exclude_layers` set it counts from `collect_placements`, so those filters cover nested symbols; rows gain `in_xref_count` when not zero and the response gains `excluded_references`. Without those options the existing fast multiplication path stays. `list_block_references` gains `include_nested: bool = False`; nested rows carry `position`, `effective_layer`, `containers`, `path` (the handle chain).

- [ ] Failing tests: with `include_nested=true, by_layer=true` the `LUM-A` row's `layers` is `{"LIGHT": 2, "E-EMERGENCY": 1, "0": 6}` (nested ones on `0` inside containers on `0`) and its values add up to `total_count`; `layer="LIGHT"` with nested counts only symbols whose effective layer is `LIGHT`; `exclude_layers=["E-EMERGENCY"]` lowers `count` by 1 and reports `excluded_references == 1`; totals without filters are unchanged (existing tests untouched and green); `list_block_references(include_nested=True)` for `LUM-A` returns 9 rows, 6 of them with `containers == ["ROOM-GROUP"]`.
- [ ] Live check `tests/live/live_counts.py`: engine totals on the containers copy equal the fast path's totals for every block name; `by_layer` totals equal `total_count`.
- [ ] Implement; run unit tests and both live checks.

---

## Step 2 of the spec: areas, rooms, lengths

### Task 5: `geometry` outlines and `areas`

**Files:** Extend `geometry.py`, `tests/test_geometry.py`; create `areas.py`, `tests/test_areas.py`.

**Produces:**

```python
def point_in_outline(point: Point, vertices: Sequence[tuple[float, float]],
                     bulges: Sequence[float] | None = None) -> bool: ...   # edge counts as inside
def outline_area(vertices, bulges=None) -> float: ...
def outline_length(vertices, bulges=None, closed: bool = True) -> float: ...

@dataclass(frozen=True)
class Outline:
    handle: str
    vertices: tuple[tuple[float, float], ...]
    bulges: tuple[float, ...]
    area: float
    length: float
    layer: str

def assign_to_outlines(points: Sequence[Point], outlines: Sequence[Outline]) -> list[str | None]: ...
def name_outlines(outlines: Sequence[Outline], labels: Sequence[tuple[str, Point]]) -> dict[str, dict]: ...
```

`assign_to_outlines` gives each point the handle of the smallest outline containing it, or `None`. `name_outlines` gives each outline `{"label": str | None, "candidates": [..]}`: the label is set only when exactly one label lies inside and that label lies in no smaller outline.

- [ ] Failing tests: unit square contains (0.5,0.5), (0,0.5) on the edge, not (1.5,0.5); a concave L shape; a square with one side bulged outward (bulge 1.0, a half circle) contains a point inside the bulge and its area is `1 + pi/8`; length of the same outline is `3 + pi/2`; nested outlines assign to the smaller; a point in none gives `None`; two labels in one outline give `label is None` with both as candidates.
- [ ] Implement; tests pass.

### Task 6: `measure_areas`, `count_blocks_by_area`, `measure_lengths`

**Files:** `adapters/*`, `services/lighting_service.py`, `tools/lighting_tools.py`, `tools/register.py`, `server.py` (construct `LightingService`), `tests/test_lighting_service.py`, `tests/live/live_areas.py`.

**Produces (adapter):**

```python
def list_outlines(self, layer: str) -> dict:
    """{"outlines": list[Outline], "open": list[str]}  # closed polylines placed directly, and handles of open ones"""
def list_labels(self, layer: str) -> dict:
    """{"labels": list[{"handle", "text", "position": Point, "containers": tuple[str, ...]}], "complete": bool}"""
def measure_layer_geometry(self, layer_pattern: str | None) -> dict:
    """{"direct": {layer: {"objects": int, "length": float}},
        "definitions": {block: {layer: {"objects": int, "length": float}}},
        "not_measured": {layer: {"splines": int, "ellipses": int}}, "units": int, "complete": bool}"""
```

Label positions inside blocks come through the same transforms as placements. Label text is the visible text (Task 10's `visible_text`; until then the raw string).

**Produces (service, each also a tool of the same name):**

```python
def measure_areas(self, area_layer: str, label_layer: str | None = None) -> dict
def count_blocks_by_area(self, name_patterns: list[str], area_layer: str | None = None,
                         label_layer: str | None = None, group_by: str = "outline",
                         container_pattern: str | None = None, per_copy: bool = False,
                         layer: str | None = None, exclude_layers: list[str] | None = None,
                         scope: str = "model") -> dict
def measure_lengths(self, layer_pattern: str | None = None, unit: str | None = None) -> dict
```

`group_by` is `"outline"` (needs `area_layer`) or `"container"`. Areas are in m2 and lengths in m when the drawing unit is known (`INSUNITS` 4 = mm, 5 = cm, 6 = m) or `unit` is given; otherwise only drawing units. Every result has `total`, `unassigned` and `reconciles: true|false` (sum of groups plus unassigned equals total). Nested lengths are `length * |scale|` per placed copy of the block; a container without uniform scale goes to `not_measured`.

- [ ] Failing service tests on a fake drawing with two outlines, one label each, 4 luminaires in the first, 2 in the second (one nested through a room block), 1 outside: counts 4, 2, `unassigned` 1, total 7, `reconciles`; `group_by="container"` with `container_pattern="ROOM*"` groups nested ones by room block and puts direct ones under `unassigned`; `per_copy=true` names a copy by the single label inside its box and lists candidates when there are two; `measure_areas` totals and flags an outline inside another; `measure_lengths` adds a 2 m line in a block placed 3 times at scale 2 as 12 m and lists a non-uniformly scaled copy under `not_measured`; open polylines appear under `skipped`.
- [ ] Live check `live_areas.py`: makes a copy of the containers copy, draws three outlines and two labels by script, and compares `count_blocks_by_area` with counts made by the script itself from the exploded copy's positions; `measure_areas` equals ZWCAD's `Area`; `measure_lengths` equals the sum of ZWCAD's `Length` for the same objects.
- [ ] Implement fake, service, tools; then ZWCAD adapter; run all.

---

## Step 3: schedule export

### Task 7: `spreadsheet` and `export_block_schedule`

**Files:** Create `spreadsheet.py`, `tests/test_spreadsheet.py`; extend service, tools, tests; `tests/live/live_schedule.py`.

**Produces:**

```python
def write_xlsx(path: Path, sheets: Mapping[str, Sequence[Sequence[str | int | float | None]]]) -> None
def write_csv(path: Path, rows: Sequence[Sequence[object]], delimiter: str = ";") -> None   # UTF-8 with BOM

def export_block_schedule(self, name_patterns: list[str], file_path: str,
        by_layer: bool = False, area_layer: str | None = None, label_layer: str | None = None,
        descriptions: dict[str, str] | None = None, split_by_attributes: list[str] | None = None,
        layer: str | None = None, exclude_layers: list[str] | None = None, scope: str = "model",
        delimiter: str = ";", overwrite: bool = False, dry_run: bool = True, confirm: bool = False) -> dict
```

`write_xlsx` produces a minimal valid workbook (zip with `[Content_Types].xml`, `_rels/.rels`, `xl/workbook.xml`, `xl/_rels/workbook.xml.rels`, `xl/styles.xml`, one `xl/worksheets/sheetN.xml` per sheet; strings as inline strings, numbers as numbers, first row bold). Sheet names are cut to 31 characters and stripped of `[]:*?/\`.

- [ ] Failing tests: a written workbook opens with `zipfile`, each part parses as XML, and cell values read back equal the input including `Kambarių šviestuvai`, `<&>"` and numbers as numeric cells; CSV starts with the UTF-8 BOM and uses the delimiter; the service preview returns rows `block_name, description, direct, nested, total` plus a totals row and the planned path; a path outside the allowlist is refused; an existing file is refused without `overwrite`; an incomplete nested scan refuses to write; `split_by_attributes=["TYPE"]` splits rows by value; the written file read back equals the preview rows.
- [ ] Implement; live check writes a schedule from the containers copy into `verification/` and compares it with `count_block_references`.

---

## Step 4: rules

### Task 8: `block_rules`, `check_block_rules`, `fix_block_layers`

**Files:** Create `block_rules.py`, `tests/test_block_rules.py`; extend adapters, service, tools, tests; `tests/live/live_rules.py`.

**Produces:**

```python
def check_rules(placements: Sequence[Placement], rules: Sequence[dict],
                layer_states: Mapping[str, dict]) -> list[dict]
# rule: {"type": "layer", "name_pattern": str, "layers": [str, ...]}
#       {"type": "duplicates", "name_pattern": str, "tolerance": float = 1.0}
#       {"type": "scale", "name_pattern": str, "allow_mirrored": bool = True}
#       {"type": "hidden", "name_pattern": str}
# violation: {"rule": int, "type", "block_name", "handle", "path", "position", "containers", "detail"}

def set_reference_layer(self, handles: list[str], layer: str, create_layer: bool) -> list[dict]   # adapter
def check_block_rules(self, rules: list[dict], scope: str = "model", limit: int = 200) -> dict
def fix_block_layers(self, name_pattern: str, target_layer: str, allowed_layers: list[str] | None = None,
                     where: str = "direct", create_layer: bool = False,
                     dry_run: bool = True, confirm: bool = False) -> dict
```

A layer rule tests the effective layer; the fix changes the symbol's own layer (inside the definition for nested ones) and reports `symbols_affected` per container as `replace_block_references` does. A nested symbol on `0` that violates only through its container is reported with `fix: "move the container"` and is not rewritten. Duplicates compare block name and position within tolerance and report every member of a group but the first.

- [ ] Failing tests for each rule type, for exact counts with `limit` truncation, for the fix preview, refusal without the write switch or `confirm`, missing target layer without `create_layer`, and that totals before and after a fix are equal while a second check finds no layer violations.
- [ ] Live check on a copy with layers changed and symbols duplicated by script.

---

## Step 5: text

### Task 9: `text_labels`

**Files:** Create `text_labels.py`, `tests/test_text_labels.py`.

**Produces:**

```python
def visible_text(raw: str, kind: str) -> str                      # kind: "text", "mtext", "mleader", "attribute"
def plan_replacement(raw: str, kind: str, pairs: Sequence[tuple[str, str]],
                     match: str = "whole", case_sensitive: bool = True) -> tuple[str | None, str]
# returns (new_raw, "replaced") | (None, "no_match") | (None, "skipped_formatting")
```

Pairs are applied in one pass over the visible text, so `[("1-1", "1-2"), ("1-2", "1-1")]` swaps. Formatting codes (`\A1;`, `{\fArial|b1;...}`, `\P`, `\H0.7x;`, `\C7;`, `\S..;`, `%%u` in single-line text) are kept byte for byte.

- [ ] Failing tests: `\A1;1-2` is visible as `1-2`; whole match of `1-2` does not touch `11-2` or `1-25`; contains match does; the swap; `{\fArial Narrow|b1|i0|c186|p34;H}` to `{\fArial Narrow|b1|i0|c186|p34;K}`; a match split by `\H0.5x;` returns `skipped_formatting`; Lithuanian letters unchanged; case-insensitive option; an escaped `\\` stays.
- [ ] Implement.

### Task 10: `find_text`, `replace_text`

**Files:** adapters, service, tools, `tests/test_lighting_service.py`, `tests/live/live_text.py`.

**Produces:**

```python
def list_text_objects(self, where: str, layer: str | None, inside_blocks: list[str] | None) -> dict   # adapter
# {"objects": list[{"handle", "kind", "raw", "layer", "container": str | None, "tag": str | None}],
#  "instances": {container: int}, "complete": bool}
def set_text_values(self, changes: list[tuple[str, str]]) -> list[dict]                               # adapter
def find_text(self, text: str, match: str = "whole", case_sensitive: bool = True, where: str = "all",
              layer: str | None = None, inside_blocks: list[str] | None = None, limit: int = 100) -> dict
def replace_text(self, replacements: list[dict], match: str = "whole", case_sensitive: bool = True,
                 where: str = "all", layer: str | None = None, inside_blocks: list[str] | None = None,
                 dry_run: bool = True, confirm: bool = False) -> dict
```

Counts report both objects changed and visible labels affected (objects inside a block times its placed copies).

- [ ] Failing tests: counts per layer and container with multiplication; preview samples of old and new; swap in one call; skipped list; refusal rules; nothing changed in preview.
- [ ] Live check on the containers copy: replace circuit label `1-2` by `9-2` inside `ka1` only; counts before and after differ by the previewed number; formatting prefix unchanged; leader text untouched unless matched.

---

## Step 6: legend

### Task 11: `draw_block_legend`

**Files:** adapters, service, tools, tests, `tests/live/live_legend.py`.

**Produces:**

```python
def draw_table(self, insertion: Point, rows: list[list[str]], layer: str, text_height: float,
               column_widths: list[float], symbols: list[str | None] | None) -> dict   # adapter: {"handle", "symbol_handles"}
def draw_block_legend(self, name_patterns: list[str], insertion_point: list[float] | None = None,
        title: str = "Legend", descriptions: dict[str, str] | None = None, layer: str = "MCP-LEGEND",
        text_height: float = 250.0, include_symbols: bool = False,
        exclude_layers: list[str] | None = None, dry_run: bool = True, confirm: bool = False) -> dict
```

Without `insertion_point` the preview proposes a point right of the drawing extents and execution is refused until a point is given. Quantities are totals with nested included, counted with the legend layer excluded.

- [ ] Failing tests: preview rows equal the count; proposed point reported; refusal without point, switch or confirm, and on an incomplete count; `include_symbols` result carries the warning and handles.
- [ ] Live check: table cells read back equal the counts; counting with `exclude_layers=["MCP-LEGEND"]` equals the totals from before.

---

## Step 7: comparison

### Task 12: `revision_compare`, `compare_block_placements`

**Files:** Create `revision_compare.py`, `tests/test_revision_compare.py`; adapters (`block_placement_sources` gains `document: str | None = None`; the active document is restored), service, tools, tests, `tests/live/live_compare.py`.

**Produces:**

```python
def compare_placements(before: Sequence[Placement], after: Sequence[Placement],
                       tolerance: float = 1.0, offset: tuple[float, float] = (0.0, 0.0)) -> dict
# {"summary": {block: {"unchanged", "added", "removed", "moved", "changed"}},
#  "added": [...], "removed": [...], "moved": [...], "changed": [...], "containers_moved": [...]}
def compare_block_placements(self, before: str, after: str, name_patterns: list[str],
        tolerance: float = 1.0, offset: list[float] | None = None, limit: int = 200,
        file_path: str | None = None, overwrite: bool = False,
        dry_run: bool = True, confirm: bool = False) -> dict
```

Matching order: same name and position; then same `key` and name (`moved`, with distance); the rest `added` or `removed`. Same position with a different layer or rotation is `changed`. When all unmatched placements under one top-level handle moved by the same vector, they are also summarised once in `containers_moved`.

- [ ] Failing tests: each category; tolerance edge; offset; duplicates at one position match one to one; a moved container gives N `moved` and one `containers_moved` line; for every block `unchanged + moved + changed + removed` equals the count before and `unchanged + moved + changed + added` the count after.
- [ ] Live check: second copy edited by script (3 added, 2 removed, 1 moved, one room block moved) reported exactly; both files unmodified; previously active document active again.

---

## Final

### Task 13: documentation and full verification

- [ ] README (tool list and count, new sections), `docs/TOOL_DESIGN.md` scenarios, `docs/ACCEPTANCE_TESTS.md`, `examples/USAGE.md`, `SERVER_INSTRUCTIONS`.
- [ ] Full `pytest`, `ruff check` on new files, every `tests/live/live_*.py`, MCP handshake shows 50 tools with ASCII-only descriptions.
