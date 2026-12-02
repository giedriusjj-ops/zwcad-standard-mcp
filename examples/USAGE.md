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

## 6. Plotting many layouts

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
