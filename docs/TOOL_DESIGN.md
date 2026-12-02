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

## 3. Not included in the first version

- Executing arbitrary CAD command strings
- Deleting layers and forced purging
- Binding and detaching XREFs, and repairing their paths
- Editing dynamic block parameters
- Boolean operations and complex 3D modeling
- Writing properties of arbitrary objects by reflection
- Automatically saving over the original file

These capabilities either carry high risk or need clearer user scenarios and compatibility testing on a real machine.
