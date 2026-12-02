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
| You need quantities of symbols such as luminaires, including those placed inside other blocks | `count_block_references`, `list_block_definitions`, `list_block_references` |
| A symbol has to be renamed, or one symbol swapped for another across the drawing | `rename_block`, `replace_block_references` |
| Title blocks in the Standard edition are attribute blocks that need bulk checking and filling in | `list_block_references`, `get_block_attributes`, `update_block_attributes` |
| Operations are risky and you worry about accidental edits or deletions | Server-side write switch, folder allowlist, write tools default to `dry_run=true`, per-call `confirm`, double confirmation for delete, explicit `file_path` for save, undo marks |

## Tool list (40)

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

Counting blocks: `count_block_references` returns exact quantities per block name and has no row limit. Filter with `name_pattern` (case-insensitive, `*` and `?` wildcards, for example `*LIGHT*`) or `layer`, and set `by_layer=true` for a per-layer breakdown. By default only references placed directly in the drawing are counted. `include_nested=true` also counts references inside other blocks, such as objects pasted as a block, multiplied by how often the containing block is used. On a large drawing that takes several calls: while `nested_complete` is `false`, call the tool again with the same arguments and it continues where it stopped. `list_block_definitions` skips ZWCAD's internal anonymous blocks (dimensions, hatches) unless `include_anonymous=true`.

Renaming and swapping blocks: `rename_block` gives a block definition a new name, for example `392 - LIGHT` to `392 - SV`. Every reference follows, including those inside other blocks, and nothing moves or changes appearance. `replace_block_references` makes references of one block point to another existing block, keeping position, rotation, scale and layer. `where` chooses what is changed: `direct` (default) for references placed in the drawing, optionally limited by `layer`, `scope` or a list of `handles`; `nested` for references inside other block definitions, optionally limited to `inside_blocks`; `all` for both. Changing a reference inside a block definition changes every placed copy of that block, and the preview reports how many symbols that is. The tool never makes a block contain itself. Attribute values are not carried over to the new block. Both tools preview by default and change the drawing only with `dry_run=false` and `confirm=true` on a server running with `ZWCAD_MCP_ALLOW_WRITE=true`; each run is one undo step.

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
5. **Write tools preview by default.** All bulk modification, drawing, plotting and export tools default to `dry_run=true`.
6. **Double confirmation for delete.** Deleting requires `dry_run=false`, `confirm=true` and `second_confirm=true`.
7. **Confirmation for save.** Saving requires `confirm=true` and a `file_path` inside an allowed folder.
8. **Batch limits.** By default at most 200 objects are written per call and at most 500 objects are returned per query.
9. **Undo grouping.** Bulk CAD modifications are placed in a single undo mark where possible, so the user can undo them inside ZWCAD.

## Requirements

- Windows 10/11
- ZWCAD Standard installed, with the ActiveX/COM automation interface available
- ZWCAD started with at least one DWG open
- Python 3.10+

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
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -e . -c requirements.lock
python -m zwcad_standard_mcp.server
```

`requirements.lock` pins the exact dependency versions the project was last tested with.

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

## Testing

The repository includes a fake adapter that does not depend on Windows or ZWCAD:

```powershell
pip install -e ".[dev]"
pytest
```

To look at the MCP tool schemas locally:

```powershell
set ZWCAD_MCP_ADAPTER=fake
python -m zwcad_standard_mcp.server
```

## Known limits

- The read-only tools, `rename_block` and `replace_block_references` have been run against ZWCAD 2020 Professional on a drawing with about 43,000 entities and on copies made from it. Opening, saving, plotting and the other tools that change a drawing still need acceptance testing on the target ZWCAD version.
- Objects specific to the Mechanical edition are not included.
- Dynamic blocks, attributes inside external references, field objects and complex proxy objects may need dedicated adaptation later. Nested blocks are counted by `count_block_references(include_nested=true)` and can be swapped by `replace_block_references(where="nested")`, but cannot be listed or read individually. A block array (MINSERT) counts as one reference.
- `plot_layouts` relies on the current layout already having a usable plot configuration; each company's PC3, PMP and paper settings need testing on a real machine.
- A folder-level batch job (`create_batch_job` with `files`) opens drawings and plots them in a background thread. If ZWCAD shows a modal dialog because of missing fonts, proxy objects or plot configuration, that thread is blocked; close all dialogs in ZWCAD and try again.
- Whole-drawing reads (`audit_drawing`, `query_entities`, `list_block_references`, `count_block_references`, `get_drawing_extents`) let ZWCAD filter and count through selection sets, so they stay fast on large drawings. Reading an object still costs a few milliseconds per property over COM, so the tools work within time budgets and say when a result is incomplete: `audit_drawing` (`block_references_complete`), `count_block_references` (`complete`, `nested_complete`) and `list_block_definitions` (`complete`).
- Block contents are remembered for up to three minutes so that a nested count can finish over several calls. The memory is dropped when another drawing becomes active, when objects are added to or removed from model space, when block definitions are added or removed, and after every change made through this server. A manual edit inside an existing block definition (BEDIT, REFEDIT) is not detected; wait three minutes or make the nested count again after such an edit.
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
├── install.bat
├── start.bat
├── mcp-config.example.json
├── docs/
├── examples/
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
