# Agent usage examples

## 1. Quick drawing check

User:

> Take a look at the current drawing and tell me how many layers it has, what the main objects are, and which blocks have attributes. Do not modify anything.

Recommended calls:

1. diagnose_cad
2. audit_drawing
3. list_block_references(scope="all_layouts", has_attributes=true)

## 2. Normalizing selected objects

The user first selects objects in CAD, then says:

> Put these objects on the OUTLINE layer and set them all to ByLayer. Show me a preview first.

Call `normalize_selected_entities` with:

```json
{
  "target_layer": "OUTLINE",
  "set_color_bylayer": true,
  "set_linetype_bylayer": true,
  "dry_run": true
}
```

After the user confirms, set `dry_run` to `false` and add `"confirm": true`. The server must be running with `ZWCAD_MCP_ALLOW_WRITE=true`.

## 3. Updating title block attributes in bulk

First query with `list_block_references`:

```json
{
  "scope": "all_layouts",
  "block_name": "A3_TITLE_BLOCK",
  "has_attributes": true,
  "limit": 50
}
```

After reading the attributes, preview the update with `update_block_attributes`:

```json
{
  "updates": [
    {
      "handle": "3AF",
      "attributes": {
        "DESIGNER": "Jane Smith",
        "CHECKER": "John Brown",
        "DATE": "2026-07-21"
      }
    }
  ],
  "dry_run": true
}
```

Once the user confirms it is correct, execute it by setting `dry_run` to `false` and adding `"confirm": true` (the server must be running with `ZWCAD_MCP_ALLOW_WRITE=true`), then call `get_block_attributes` to verify.

## 4. Counting luminaires

User:

> How many luminaires of each type are in this drawing? Count the ones inside other blocks too.

Call `count_block_references` with:

```json
{
  "name_pattern": "*LIGHT*",
  "by_layer": true,
  "include_nested": true
}
```

Each row gives `count` (placed directly in the drawing), `nested_count` (inside other blocks) and `total_count`. If the result says `nested_complete` is `false`, repeat the same call until it is `true` before reporting totals. If the block names are unknown, call `count_block_references` without `name_pattern` first to see the most used blocks.

## 5. Renaming or swapping a luminaire block

User:

> Rename the block 392 - LIGHT to 392 - SV.

Call `rename_block` with:

```json
{
  "old_name": "392 - LIGHT",
  "new_name": "392 - SV",
  "dry_run": true
}
```

User:

> On layer LIGHT, replace every 392 - LIGHT with spot light symbol.

Call `replace_block_references` with:

```json
{
  "old_name": "392 - LIGHT",
  "new_name": "spot light symbol",
  "where": "direct",
  "layer": "LIGHT",
  "dry_run": true
}
```

Show the user the previewed counts. Use `"where": "nested"` (optionally with `inside_blocks`) for luminaires inside other blocks; if `nested_complete` is `false`, repeat the preview until it is `true`. Once the user confirms, repeat the call with `dry_run` set to `false` and `"confirm": true`, then call `count_block_references` to verify.

## 6. Luminaire schedule to Excel

User:

> Make me a luminaire schedule in Excel, with the quantities per layer.

Call `export_block_schedule` with:

```json
{
  "name_patterns": ["*LIGHT*", "spot*"],
  "file_path": "D:\\Project\\luminaire-schedule.xlsx",
  "by_layer": true,
  "descriptions": {"392 - LIGHT": "Recessed downlight 12 W"},
  "dry_run": true
}
```

Show the previewed rows and totals. If `complete` is `false`, repeat the call until it is `true`. Once the user agrees, repeat with `dry_run` set to `false` and `"confirm": true`. `file_path` must be inside a folder listed in `ZWCAD_MCP_ALLOWED_DIRS`.

## 7. Luminaires per room

If the rooms are closed polylines on a layer, call `count_blocks_by_area` with:

```json
{
  "name_patterns": ["*LIGHT*"],
  "area_layer": "ROOMS",
  "label_layer": "ROOM-NO"
}
```

If the drawing is an export where each room type is a block, there are no outlines. Group by the room block instead:

```json
{
  "name_patterns": ["*LIGHT*"],
  "group_by": "container",
  "container_pattern": "ka*",
  "per_copy": true
}
```

Report the groups together with `unassigned`; `reconciles` says whether they add up to `total`.

## 8. What changed between two revisions

Both drawings must be open in ZWCAD (`list_documents` shows their names). Call `compare_block_placements` with:

```json
{
  "before": "plan-rev-A.dwg",
  "after": "plan-rev-B.dwg",
  "name_patterns": ["*LIGHT*"]
}
```

Repeat the call while `complete` is `false`. Report the `summary` per block and the `containers_moved` lines first, then the lists. If the note says the drawings share no object handles, the newer file was exported again: tell the user that moved symbols appear as removed plus added.

## 9. Checking and repairing layers

Call `check_block_rules` with:

```json
{
  "rules": [
    {"type": "layer", "name_pattern": "*LIGHT*", "layers": ["E-LIGHT"]},
    {"type": "duplicates", "name_pattern": "*LIGHT*", "tolerance": 1.0},
    {"type": "scale", "name_pattern": "*LIGHT*"},
    {"type": "hidden", "name_pattern": "*LIGHT*"}
  ]
}
```

Layer violations can be repaired with `fix_block_layers` (`name_pattern`, `target_layer`, `where`): preview first, show how many references and placed symbols change, then run with `dry_run` set to `false` and `"confirm": true`. Doubles and resized symbols are reported only; the user decides what to do with them.

## 10. Renumbering labels

Call `find_text` first to see how many labels there are, then `replace_text` with:

```json
{
  "replacements": [
    {"find": "1-1", "replace": "1-2"},
    {"find": "1-2", "replace": "1-1"}
  ],
  "dry_run": true
}
```

The pairs are applied together, so this swaps the two labels. Show `objects_to_change`, `labels_affected` and anything under `skipped` before asking for confirmation.

## 11. Drawing a legend

Call `draw_block_legend` with `name_patterns` only. The preview returns the rows and a `proposed_insertion_point`. After the user agrees to the point (or gives another), call again with `insertion_point`, `dry_run` set to `false` and `"confirm": true`.

## 12. Plotting many layouts

Call `plot_layouts` with:

```json
{
  "layout_names": ["A01", "A02", "A03"],
  "output_dir": "D:\\Project\\PDF",
  "plot_configuration": "DWG To PDF.pc3",
  "extension": "pdf",
  "dry_run": true
}
```

`output_dir` must be inside a folder listed in `ZWCAD_MCP_ALLOWED_DIRS`.
