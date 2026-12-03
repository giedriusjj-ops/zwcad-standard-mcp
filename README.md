# ZWCAD Standard MCP

A local MCP server for **ZWCAD Standard**. It does not mechanically expose every COM method to a large language model. Instead it provides a set of medium-grained, batch-capable, previewable and verifiable tools built around the common pain points of CAD users.

Underneath, it uses ZWCAD's public ActiveX/COM API and connects to the ZWCAD instance running on the local machine through `pywin32`. The MCP layer uses the official Python SDK.

> This project does not include the proprietary capabilities of ZWCAD Mechanical, such as its drawing frames, mechanical title blocks, BOM, balloons or mechanical standards environment.

## User problems it solves

| User pain point | Capability |
|---|---|
| The AI cannot connect to CAD, or the version and current drawing are unclear | `diagnose_cad`, `get_cad_app_info`, `get_current_document` |
| You receive an unfamiliar DWG and do not know its layers, objects and blocks | `audit_drawing`, `list_layers`, `query_entities`, `list_block_references` |
| An imported drawing has everything on layer 0, with colors and linetypes not ByLayer | `normalize_selected_entities`, `ensure_layers`, `update_entity_properties` |
| You need to read, modify or transform a group of objects in bulk | `get_selected_entities`, `get_entity_details`, `transform_entities` |
| Repeatedly drawing simple geometry, text and common dimensions | `create_entities_batch` |
| Switching between many layouts to plot PDFs one by one, or previewing the plot area and device capabilities first | `list_layouts`, `plot_layouts`, `preview_plot_scope`, `get_plot_capabilities`, `create_batch_job`, `scan_cad_folder` |
| You need quantities of symbols such as luminaires, including those placed inside other blocks | `count_block_references`, `export_block_schedule`, `count_blocks_by_area` |
| A symbol has to be renamed, or one symbol swapped for another across the drawing | `rename_block`, `replace_block_references` |
| You need a luminaire schedule in Excel, with quantities per room or per layer | `export_block_schedule`, `count_blocks_by_area`, `measure_areas` |
| You need cable, track or LED strip lengths per layer | `measure_lengths` |
| A new revision arrived and you need to know which luminaires were added, removed or moved | `compare_block_placements` |
| Symbols are on the wrong layer, doubled, resized or hidden, and the counts cannot be trusted | `check_block_rules`, `fix_block_layers` |
| Circuit numbers or type codes in labels have to be found or renumbered | `find_text`, `replace_text` |
| The drawing needs a legend with quantities | `draw_block_legend` |
| Title blocks in the Standard edition are attribute blocks that need bulk checking and filling in | `list_block_references`, `get_block_attributes`, `update_block_attributes` |
| Operations are risky and you worry about accidental edits or deletions | Server-side write switch, folder allowlist, write tools default to `dry_run=true`, per-call `confirm`, double confirmation for delete, explicit `file_path` for save, undo marks |

## Tool list (50)

### System diagnostics

- `diagnose_cad`
- `get_cad_app_info`
- `audit_drawing`

### Documents

- `get_current_document`
- `list_documents`
- `activate_document`
- `save_document`

### Layers

- `list_layers`
- `ensure_layers`

### Reading and modifying objects

- `get_selected_entities`
- `query_entities`
- `get_entity_details`
- `update_entity_properties`
- `normalize_selected_entities`
- `transform_entities`
- `delete_entities`

> `get_selected_entities` also returns the list of selected handles, the merged bounding box, the space the objects are in (model/paper) and whether the selection is empty.

### Basic drawing

- `create_entities_batch`

Supports: lines, circles, arcs, lightweight polylines, single-line text, multiline text, block references, and aligned/rotated/radial/diametric dimensions.

### Layouts, plotting and extents

- `list_layouts`
- `activate_layout`
- `get_layout_plot_settings`
- `get_plot_capabilities`
- `preview_plot_scope`
- `get_current_view`
- `get_drawing_extents`
- `plot_layouts`
- `export_drawing`
- `verify_export_files`

Supports: reading plot devices, paper sizes and plot styles; previewing the plot area; plotting by display, drawing extents, window, layout and other areas; and verifying that the output files are complete and the plot range is plausible.

### Blocks

- `list_block_definitions`
- `count_block_references`
- `list_block_references`
- `get_block_attributes`
- `update_block_attributes`
- `insert_blocks_batch`
- `rename_block`
- `replace_block_references`

Counting blocks: `count_block_references` returns exact quantities per block name and has no row limit. Filter with `name_pattern` (case-insensitive, `*` and `?` wildcards, for example `*LIGHT*`) or `layer`, and set `by_layer=true` for a per-layer breakdown. By default only references placed directly in the drawing are counted. `include_nested=true` also counts references inside other blocks, such as objects pasted as a block, multiplied by how often the containing block is used. With `include_nested=true`, `layer` and `by_layer` use the layer each symbol is shown on: its own layer, or, for a symbol on layer `0` inside a block, the layer of the block that holds it. `exclude_layers` leaves out symbols shown on the named layers (wildcards allowed), for example the sample symbols of a legend. On a large drawing that takes several calls: while `nested_complete` is `false`, call the tool again with the same arguments and it continues where it stopped. `list_block_definitions` skips ZWCAD's internal anonymous blocks (dimensions, hatches) unless `include_anonymous=true`.

Renaming and swapping blocks: `rename_block` gives a block definition a new name, for example `392 - LIGHT` to `392 - SV`. Every reference follows, including those inside other blocks, and nothing moves or changes appearance. `replace_block_references` makes references of one block point to another existing block, keeping position, rotation, scale and layer. `where` chooses what is changed: `direct` (default) for references placed in the drawing, optionally limited by `layer`, `scope` or a list of `handles`; `nested` for references inside other block definitions, optionally limited to `inside_blocks`; `all` for both. Changing a reference inside a block definition changes every placed copy of that block, and the preview reports how many symbols that is. The tool never makes a block contain itself. Attribute values are not carried over to the new block. Both tools preview by default and change the drawing only with `dry_run=false` and `confirm=true` on a server running with `ZWCAD_MCP_ALLOW_WRITE=true`; each run is one undo step.

### Lighting work

- `export_block_schedule`
- `count_blocks_by_area`
- `measure_areas`
- `measure_lengths`
- `compare_block_placements`
- `check_block_rules`
- `fix_block_layers`
- `find_text`
- `replace_text`
- `draw_block_legend`

These tools are for drawings where a luminaire is a block. They all work from the real position of every symbol, including symbols inside room blocks that are placed several times, rotated or mirrored. On a large drawing the first call may answer `complete: false` with no numbers: call the tool again with the same arguments and it continues where it stopped.

Every answer is read from the drawing as it is at that moment. Nothing is remembered from one question to the next, so an edit made by hand in ZWCAD (a moved symbol, a changed layer or text, a stretched line) is always seen by the next question. The price is time: on a large drawing each new question takes the same several calls again. Only an unfinished answer is continued, and only by the same tool with the same arguments; do not edit the drawing between those calls.

Schedule to Excel: `export_block_schedule` writes one row per block with direct, nested and total quantity, a totals row, and notes with the drawing name and date. The file is `.xlsx` (written without any extra library, opens in any Excel language) or `.csv`. Optional columns: per layer (`by_layer`), per room outline (`area_layer`, `label_layer`), a description per block (`descriptions`), and one row per attribute value such as a type code (`split_by_attributes`). The file must be inside an allowed folder; it is previewed first and written with `dry_run=false` and `confirm=true`. Writing this file does not need the write switch, because the drawing is not changed.

Per room: `count_blocks_by_area` counts symbols inside each closed polyline on a layer you name (`area_layer`), and names each outline by the single text found inside it (`label_layer`). A drawing exported from other software often has no room outlines; then use `group_by="container"`, which groups symbols by the room block that holds them, with `per_copy=true` for one line per placed copy. Symbols in no room are reported as `unassigned`, and the groups plus `unassigned` always add up to the total. `measure_areas` gives the area and perimeter of the same outlines. An outline that was drawn twice on the same spot is marked (`duplicate_of`), receives no symbols and is left out of the net area; outlines that partly overlap are marked (`overlaps`) with a warning, because the shared floor is then part of both areas. Outlines are in model space: with another `scope`, symbols drawn on paper layouts are listed under `unassigned`. A room copy is named first by a label that belongs to it (a text inside the room block, or an attribute of that copy) and otherwise by a label lying in its box.

Lengths: `measure_lengths` adds up lines, polylines, arcs and circles per layer, for cable routes, track or LED strip, including geometry inside blocks. It reads model space only and is drawn length only: no vertical runs, slack or waste. Splines, ellipses, multilines and helixes are listed as not measured, as are blocks that are stretched or skewed, and block arrays are named because only their first copy is measured.

Two revisions: `compare_block_placements` compares two drawings that are both open in ZWCAD and reports, per block, how many symbols are unchanged, added, removed, moved or changed (layer, rotation, size), with coordinates. A room block that was moved is reported once, with the number of symbols in it. Moved symbols can only be recognised when the newer file is an edited copy of the older one. The tool checks this itself: when the symbols found at the same spot in both drawings are not the same objects (as after a fresh export, where every object gets a new identity), it does not look for moves, says so in `notes`, and reports `handles_used: false`; a moved symbol then shows as one removed and one added. `use_handles=false` forces that. Neither drawing is changed. The full lists can be saved to `.xlsx` or `.csv` under the same file rules as the schedule.

Checks: `check_block_rules` reports symbols on a wrong layer, doubled symbols on one spot, resized or stretched symbols, and symbols on layers that are off or frozen. `fix_block_layers` moves symbols that are on a wrong layer to the right one; it does not move, delete or resize anything.

Labels: `find_text` finds labels such as circuit numbers in single-line text, multiline text, leader text and attribute values, as they read on screen. `replace_text` replaces them and keeps the formatting; several replacements in one call are applied together, so two labels can be swapped. By default the whole label must match, so `1-2` does not hit `11-2`. A label is skipped and listed, never half-changed, when formatting interrupts the match. Text inside an external reference is found and reported but never replaced. A label that is a field (text that ZWCAD fills in from an object or a property) becomes ordinary text when it is replaced. If ZWCAD stores a replacement differently from what was asked, the old text is put back and the label is listed as not changed.

Legend: `draw_block_legend` draws a table with the title, one row per block and a total, on its own layer (`MCP-LEGEND`). Without `insertion_point` the preview proposes a point to the right of the drawing and nothing is drawn. `include_symbols=true` adds a sample of each block beside its row; those samples are ordinary block references, so count with `exclude_layers=["MCP-LEGEND"]` afterwards. A new table is drawn each time; an earlier one is not updated.

`fix_block_layers`, `replace_text` and `draw_block_legend` change the drawing: they preview by default and run only with `dry_run=false` and `confirm=true` on a server started with `ZWCAD_MCP_ALLOW_WRITE=true`; each run is one undo step.

### File management

- `scan_cad_folder`
- `open_document`
- `close_document`
- `create_batch_job`
- `get_batch_job_status`

> Folder-level batch plotting: first use `scan_cad_folder` to list all CAD files in the target folder, then call `create_batch_job(total=N, operation="plot_pdf", files=[...], output_dir=..., config={"plot_configuration": "DWG to PDF.pc5", "extension": "pdf"}, dry_run=false, confirm=true)`, where `total` is the number of files. A background thread opens each file read-only, plots it to PDF and closes it; poll progress with `get_batch_job_status`. The batch job runs in a separate COM adapter instance, so it does not compete with the interactive session for the main thread.

## Safety defaults

1. **Server-side write switch.** Modifying a drawing and saving require the operator to start the server with `ZWCAD_MCP_ALLOW_WRITE=true`; the default is `false`. The switch is enforced on the server, and the caller (the AI model) cannot turn it on from within a call.
2. **Folder allowlist.** Every file or folder path argument (scan, open, save, plot, export, verify, batch job) must be inside a folder listed in `ZWCAD_MCP_ALLOWED_DIRS`. When it is not configured, every tool that takes a path is refused. Paths outside the allowlist, including UNC paths of the form `\\server\share`, are refused before the filesystem is accessed.
3. **Per-call confirmation.** Real execution also needs `confirm=true` on each call (delete also needs `second_confirm=true`, and save also needs `file_path`). Note that the model fills in `confirm` itself, so it only guards against accidents and is not a security boundary. The real boundaries are the two items above and your MCP client's approval of tool calls.
4. **Drawing content is data.** Text, attributes, layer names and block names in a drawing are returned to the model as they are. A drawing from an unknown source may contain text meant to steer the model, so keep per-call approval on in your client for write tools and `open_document`.
5. **Write tools preview by default.** All bulk modification, drawing, plotting and export tools default to `dry_run=true`. `export_block_schedule` and `compare_block_placements` write a spreadsheet file and nothing else: that needs an allowed folder and `confirm=true`, but not the write switch, and an existing file is replaced only with `overwrite=true`.
6. **Double confirmation for delete.** Deleting requires `dry_run=false`, `confirm=true` and `second_confirm=true`.
7. **Confirmation for save.** Saving requires `confirm=true` and a `file_path` inside an allowed folder.
8. **Batch limits.** By default at most 200 objects are written per call and at most 500 objects are returned per query. Three tools have no such limit, because their job is to change every match in one undo step: `replace_block_references`, `fix_block_layers` and `replace_text`. Their preview states how many objects one run will change; read it before confirming.
9. **Undo grouping.** Bulk CAD modifications are placed in a single undo mark where possible, so the user can undo them inside ZWCAD.

## Requirements

- Windows 10/11
- ZWCAD Standard installed, with the ActiveX/COM automation interface available
- ZWCAD started with at least one DWG open
- Python 3.13, 64-bit, for Windows, from [python.org](https://www.python.org/downloads/windows/) or the Microsoft Store. The locked library versions are made for exactly this Python version; other versions are not supported by `install.bat`.
- Internet access to pypi.org during installation only. The server itself makes no network connections in the default `stdio` mode.

Nothing else has to be installed by hand. `install.bat` installs these libraries into a private folder (`.venv`) next to the server, and nothing system-wide:

| Library | Version | Why it is needed |
|---|---|---|
| `mcp` | 1.30.0 | The MCP protocol: how Claude, ChatGPT and other clients talk to the server |
| `pydantic` | 2.14.4 | Checks the arguments of every tool call |
| `pywin32` | 312 | Talks to ZWCAD through Windows COM automation |

These three bring 27 further libraries with them (30 in total); all of them are listed with exact versions in `requirements.lock`.

Default COM ProgID:

```text
ZWCAD.Application
```

Some versions or installations use a different ProgID; change it with `ZWCAD_MCP_PROG_ID`.

## Installation

### One-click install

Double-click:

```text
install.bat
```

When installation finishes, start ZWCAD and open a DWG, then run:

```text
start.bat
```

### Command-line install

```powershell
python3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install --require-hashes --only-binary :all: -r requirements.lock
.venv\Scripts\python.exe scripts\link_source.py
.venv\Scripts\python.exe -m zwcad_standard_mcp.server
```

### Locked library versions

Installation is protected against tampered or swapped libraries (a supply-chain attack):

- `requirements.lock` lists every library the server uses, directly or indirectly, with its exact version and the SHA-256 checksums of the files PyPI publishes for it. pip is run with `--require-hashes`, so a file with a different checksum, a different version, or a library that is not on the list is refused.
- `--only-binary :all:` allows only prebuilt packages, so no library gets to run its own build code during installation.
- Nothing else is downloaded: pip is not upgraded, and the server is linked from the `src` folder by `scripts/link_source.py` instead of being built, which would fetch build tools that are not on the list.
- `requirements-dev.lock` is the same list plus the test tools (`pytest`, `ruff`).
- `tests/test_dependency_lock.py` fails if a library is added without an exact version and checksum.

The lock records the versions the tests were run with. It cannot tell whether one of those releases was already harmful when it was published; it guarantees that every installation gets exactly the same files.

To change a version on purpose: install it in `.venv`, run the tests, run `python scripts/update_lock.py`, and review the difference in the lock files before committing.

## MCP client configuration

Copy `mcp-config.example.json` and change the absolute paths for your machine:

```json
{
  "mcpServers": {
    "zwcad-standard": {
      "command": "D:\\path\\to\\zwcad-standard-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-m", "zwcad_standard_mcp.server"],
      "env": {
        "ZWCAD_MCP_PROG_ID": "ZWCAD.Application",
        "ZWCAD_MCP_TRANSPORT": "stdio",
        "ZWCAD_MCP_ALLOW_WRITE": "false",
        "ZWCAD_MCP_ALLOWED_DIRS": "D:\\CAD\\Projects;D:\\CAD\\Publish"
      }
    }
  }
}
```

The permission model has three layers. The first two are set by configuration and need a server restart to change:

- `ZWCAD_MCP_ALLOW_WRITE`: whether modifying drawings and saving are allowed. Read-only queries, plotting and export work without it, with two exceptions that do need it: `plot_layouts` with `override_policy="persistent"` (which keeps the changed plot settings in the drawing) and `close_document` with `save_changes=true`.
- `ZWCAD_MCP_ALLOWED_DIRS`: the folders that may be accessed; separate several folders with `;`.
- Read-only operations (`diagnose_cad`, reading, querying, listing layers) are always available.
- For a write operation, first look at the preview with `dry_run=true`; once it is correct, run it for real with `dry_run=false, confirm=true`.
- Delete needs `confirm=true` and `second_confirm=true`; save needs `confirm=true` and a `file_path`.

## Recommended verification order

### Stage 1: read-only connectivity

1. `diagnose_cad`
2. `get_current_document`
3. `audit_drawing`
4. `list_layers`
5. `get_selected_entities`

### Stage 2: low-risk modification

1. In ZWCAD, make a copy of a drawing to test on.
2. Select a few objects.
3. Call `normalize_selected_entities(dry_run=true)`.
4. Check the preview.
5. Restart the server with `ZWCAD_MCP_ALLOW_WRITE=true`, then call `normalize_selected_entities` again with `dry_run=false, confirm=true`.
6. Test one Undo in ZWCAD.

### Stage 3: Standard-edition title block

1. Find the title block with `list_block_references(has_attributes=true)`.
2. Read the attribute TAGs with `get_block_attributes`.
3. Preview with `update_block_attributes(dry_run=true)`.
4. After the user confirms, execute with `dry_run=false, confirm=true`.
5. Read the attributes again to verify.

### Stage 4: folder-level batch plotting

1. `scan_cad_folder(path="target folder")` lists all DWG/DXF/DWT files.
2. `create_batch_job(total=N, operation="plot_pdf", files=[...], output_dir=".../Publish", config={"plot_configuration": "DWG to PDF.pc5", "extension": "pdf"}, dry_run=false, confirm=true)` creates and runs the batch job.
3. `get_batch_job_status(job_id=...)` polls progress.
4. `verify_export_files(file_paths=[...])` verifies the output.

## Examples

### Normalize the currently selected objects

```json
{
  "target_layer": "OUTLINE",
  "set_color_bylayer": true,
  "set_linetype_bylayer": true,
  "dry_run": true
}
```

### Draw a rectangle and a hole in one batch

```json
{
  "entities": [
    {
      "entity_type": "lwpolyline",
      "layer": "OUTLINE",
      "params": {
        "vertices": [[0, 0], [300, 0], [300, 200], [0, 200]],
        "closed": true
      }
    },
    {
      "entity_type": "circle",
      "layer": "HOLE",
      "params": {"center": [25, 25, 0], "radius": 5}
    }
  ],
  "dry_run": true
}
```

### Update a Standard-edition title block attribute block

```json
{
  "updates": [
    {
      "handle": "3AF",
      "attributes": {
        "DESIGNER": "Jane Smith",
        "DATE": "2026-07-21"
      }
    }
  ],
  "dry_run": true
}
```

## Configuration

| Environment variable | Default | Description |
|---|---:|---|
| `ZWCAD_MCP_PROG_ID` | `ZWCAD.Application` | COM ProgID |
| `ZWCAD_MCP_ALLOW_WRITE` | `false` | Whether modifying drawings and saving are allowed (enforced on the server) |
| `ZWCAD_MCP_ALLOWED_DIRS` | empty | Folders that may be accessed, separated by `;`; when empty, every tool that takes a path is refused |
| `ZWCAD_MCP_AUTO_START` | `false` | Whether to start ZWCAD automatically when no running instance is found |
| `ZWCAD_MCP_MAX_QUERY_RESULTS` | `500` | Maximum number of results returned by one query |
| `ZWCAD_MCP_MAX_BATCH_SIZE` | `200` | Maximum number of items in one bulk write |
| `ZWCAD_MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http` (the latter has no authentication, so any process on the machine can call it; using only `stdio` is recommended) |
| `ZWCAD_MCP_ADAPTER` | `com` | `com`; can be set to `fake` for testing |
| `ZWCAD_MCP_LOG_LEVEL` | `INFO` | Log level |
| `ZWCAD_MCP_TOOLS` | `all` | `all` offers every tool; `lighting` offers the lighting tools only (see below) |

### Fewer tools for lighting work

Every tool's description is sent to the AI model at the start of each conversation, whether the tool is used or not. With all 50 tools that is about 48,000 characters (roughly 12,000 tokens). If you only do lighting work, add `"ZWCAD_MCP_TOOLS": "lighting"` to the `env` block of the client configuration and restart the client. The server then offers 18 tools, about 25,000 characters (roughly 6,300 tokens):

- the ten lighting tools: `export_block_schedule`, `count_blocks_by_area`, `measure_areas`, `measure_lengths`, `compare_block_placements`, `check_block_rules`, `fix_block_layers`, `find_text`, `replace_text`, `draw_block_legend`;
- eight read-only tools they rely on: `diagnose_cad`, `get_current_document`, `list_documents`, `list_layers`, `list_layouts`, `list_block_definitions`, `count_block_references`, `list_block_references`.

Opening, saving, plotting, exporting and general editing of drawings are not offered in this tool set; open the drawings in ZWCAD yourself. The safety rules are the same in both tool sets. Any other value stops the server at start with a message naming the setting.

## Testing

The repository includes a fake adapter that does not depend on Windows or ZWCAD:

```powershell
.venv\Scripts\python.exe -m pip install --require-hashes --only-binary :all: -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

The scripts in `tests/live/` check the lighting tools against a running ZWCAD. Each one works on throwaway copies of a test drawing in a folder you name, compares the tool's result with values read from ZWCAD in an independent way, prints `MATCH` or the differences, and closes the copies without saving:

```powershell
.venv\Scripts\python.exe tests\live\live_schedule.py C:\path\to\verification
```

`live_fresh.py` is the one to run after any change to how the server reads a drawing: it edits objects by hand between two questions and requires the second answer to show the edit. Run the live scripts one after another, never two at once.

To look at the MCP tool schemas locally:

```powershell
set ZWCAD_MCP_ADAPTER=fake
python -m zwcad_standard_mcp.server
```

## Known limits

- The read-only tools, `rename_block`, `replace_block_references` and the ten lighting tools have been run against ZWCAD 2020 Professional on a drawing with about 43,000 entities and on copies made from it. Opening, saving, plotting and the other tools that change a drawing still need acceptance testing on the target ZWCAD version. That one run of a changing tool is undone by a single undo in ZWCAD has not been checked by hand for the lighting tools.
- Room outlines for `count_blocks_by_area` and `measure_areas` must be closed polylines drawn directly in model space. Outlines inside a block, and rooms bounded only by wall lines, are not recognised; use `group_by="container"` when the rooms are blocks.
- `measure_lengths` reads model space only. It does not measure splines, ellipses, multilines, helixes, or geometry inside a block that is stretched or skewed; it lists them instead. A circle counts with its circumference.
- `compare_block_placements` needs both revisions open in ZWCAD and switches between them while it reads (the drawing that was active is active again afterwards; if ZWCAD does not switch back, the tool stops with an error that names the drawing that is active now). It compares positions in model space only. Two symbols stacked on one spot at different heights can be paired with each other.
- `find_text` and `replace_text` do not read dimension text or table cells. Text inside external references is found and reported, never replaced. Replacing a label that is a field turns it into ordinary text.
- `draw_block_legend` draws a new table each time. Its column widths assume about one text height per character, so a very wide font may wrap inside a cell.
- ZWCAD 2020 crashed once during testing when a second drawing was opened through automation while the first was still loading. The server itself opens one drawing per call; open drawings one at a time.
- Objects specific to the Mechanical edition are not included.
- Dynamic blocks, attributes inside external references, field objects and complex proxy objects may need dedicated adaptation later. Nested blocks are counted by `count_block_references(include_nested=true)`, can be swapped by `replace_block_references(where="nested")`, and are located at their real position by the lighting tools; `list_block_references` still lists only references placed directly in the drawing. A block array (MINSERT) counts as one reference and what it holds is counted once, as its first copy; the lighting tools say so when they meet one. Explode an array to count every copy.
- `plot_layouts` relies on the current layout already having a usable plot configuration; each company's PC3, PMP and paper settings need testing on a real machine.
- A folder-level batch job (`create_batch_job` with `files`) opens drawings and plots them in a background thread. If ZWCAD shows a modal dialog because of missing fonts, proxy objects or plot configuration, that thread is blocked; close all dialogs in ZWCAD and try again.
- Whole-drawing reads (`audit_drawing`, `query_entities`, `list_block_references`, `count_block_references`, `get_drawing_extents`) let ZWCAD filter and count through selection sets, so they stay fast on large drawings. Reading an object still costs a few milliseconds per property over COM, so the tools work within time budgets and say when a result is incomplete: `audit_drawing` (`block_references_complete`), `count_block_references` (`complete`, `nested_complete`) and `list_block_definitions` (`complete`).
- What the server has read from a drawing is kept only while an answer is unfinished (`complete: false`), so that the same call can continue it; it is dropped after every finished answer, after every error, after every change made through this server, and before any different question. A finished answer therefore always shows the drawing as it is. The one gap left: an edit made by hand between the calls of one unfinished read can be missed when it adds or removes no object (ZWCAD 2020 offers no way to see such an edit cheaply). Do not edit while a read is unfinished; if you did, ask the question again after it finishes.
- `get_drawing_extents` reads ZWCAD's EXTMIN/EXTMAX. After objects are deleted these can stay larger than the real extents until the drawing is regenerated.
- `query_entities` with `text_contains` lets ZWCAD match the text of TEXT, MTEXT and ATTDEF objects. A match that straddles the 250-character chunks of a very long MTEXT can be missed.
- Nested counting keeps what it has read about block definitions for up to three minutes. If a block definition is edited in that time, call again later for fresh numbers.
- An undo mark makes it easy for the user to undo, but it is not an automatic database-level transaction rollback.

## Project structure

```text
zwcad-standard-mcp/
├── README.md
├── pyproject.toml
├── requirements.lock
├── requirements-dev.lock
├── install.bat
├── start.bat
├── mcp-config.example.json
├── docs/
├── examples/
├── scripts/
├── src/zwcad_standard_mcp/
│   ├── adapters/
│   ├── services/
│   ├── tools/
│   ├── config.py
│   ├── models.py
│   ├── paths.py
│   └── server.py
└── tests/
```

## References

- ZWCAD Application Development Support: https://www.zwsoft.com/support/zwcad-devdoc
- Official MCP Python SDK: https://github.com/modelcontextprotocol/python-sdk
- ZWCAD Mechanical MCP reference implementation: https://github.com/john0909/ZWCAD-Mechanical-MCP
