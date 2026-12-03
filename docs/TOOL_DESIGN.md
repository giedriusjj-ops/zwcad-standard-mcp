# Tool Design: deriving MCP capabilities from user scenarios

## 1. Design principles

### Do not expose all-purpose reflection tools

Tools of the following form are prohibited:

```text
invoke_com_method(class_name, method_name, args)
execute_command(command_string)
```

Reasons: the permission boundary is too wide, the parameters cannot be validated, the results are hard to audit, and the model's choice of tool becomes unstable.

### Use medium granularity and prefer batches

Recommended:

```text
update_entity_properties(handles, properties)
update_block_attributes(updates)
create_entities_batch(entities)
plot_layouts(layout_names, output_dir)
```

These tools can be orchestrated by a Skill, yet they do not need a separate MCP round trip for every object.

### Read before writing

Every high-risk scenario follows:

```text
diagnose → query → dry_run preview → user confirms → execute → read again to verify
```

## 2. Scenarios and the tools they depend on

### Scenario A: quick inventory of an unfamiliar drawing

Goal: after receiving a supplier's drawing, the user quickly understands its layers, entities, blocks and layouts.

Tools:

- diagnose_cad
- get_current_document
- audit_drawing
- list_layers
- list_block_references
- list_layouts

### Scenario B: normalizing the layers and properties of imported objects

Goal: correct objects that are all on layer 0, with explicitly assigned colors and with linetypes that are not ByLayer.

Tools:

- get_selected_entities
- ensure_layers
- normalize_selected_entities
- update_entity_properties
- get_entity_details

### Scenario C: generating simple geometry from parameters

Goal: reduce the repeated drawing of rectangular plates, hole arrays, text and dimensions.

Tools:

- ensure_layers
- create_entities_batch
- get_entity_details

### Scenario D: batch plotting of many layouts

Goal: reduce the work of switching layouts one by one and naming the PDFs.

Tools:

- get_current_document
- list_layouts
- plot_layouts

### Scenario E: bulk maintenance of Standard-edition title blocks

Goal: maintain the title blocks (which are attribute blocks) in each layout.

Tools:

- list_block_references
- get_block_attributes
- update_block_attributes
- save_document

### Scenario F: quantities of symbols such as luminaires

Goal: count how many of each block a drawing contains, including blocks placed inside other blocks (for example a room layout pasted as a block), without reading every reference into the conversation.

Tools:

- count_block_references
- list_block_definitions
- list_block_references

### Scenario G: renaming a symbol or swapping one symbol for another

Goal: give a block a new name, or make references of one block use another block, in the drawing and inside other blocks, with an exact preview of how many symbols change before anything is written.

Tools:

- count_block_references
- rename_block
- replace_block_references

### Scenario H: a luminaire schedule, per room or per layer

Goal: hand over quantities as a spreadsheet, split by room or layer, where the rooms are either closed outlines on a layer or room blocks placed several times, and every number can be reconciled with the total.

Tools:

- export_block_schedule
- count_blocks_by_area
- measure_areas
- measure_lengths

### Scenario I: what changed between two revisions

Goal: with the older and the newer drawing both open, get exact counts of luminaires added, removed, moved and changed, with coordinates, without reading either drawing object by object into the conversation.

Tools:

- list_documents
- compare_block_placements

### Scenario J: can the counts be trusted

Goal: find symbols on the wrong layer, doubled on one spot, resized or hidden before quantities are reported, and repair the layer mistakes with a preview.

Tools:

- check_block_rules
- fix_block_layers

### Scenario K: renumbering labels and drawing a legend

Goal: find and replace circuit numbers or type codes wherever they are written (text, multiline text, leaders, attributes, inside blocks) without touching formatting, and draw a quantity table into the drawing.

Tools:

- find_text
- replace_text
- draw_block_legend

All of scenarios H to K rest on one piece of arithmetic: the real position, rotation, size and shown layer of every block reference, including references inside other blocks. It is computed once per drawing and checked against a copy of the same drawing in which every block was exploded.

## 3. Not included in the first version

- Executing arbitrary CAD command strings
- Deleting layers and forced purging
- Binding and detaching XREFs, and repairing their paths
- Editing dynamic block parameters
- Boolean operations and complex 3D modeling
- Writing properties of arbitrary objects by reflection
- Automatically saving over the original file
- Lighting calculations (lux levels, spacing, uniformity) and photometric data
- Recognising rooms from wall lines; a room is a closed outline on a layer or a room block
- Updating a legend table that was drawn earlier

These capabilities either carry high risk or need clearer user scenarios and compatibility testing on a real machine.
