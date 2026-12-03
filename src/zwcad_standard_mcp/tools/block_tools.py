from __future__ import annotations

from typing import Any

from zwcad_standard_mcp.models import BlockAttributePatch
from zwcad_standard_mcp.services import CadService

from .common import invoke


def register_block_tools(mcp: Any, service: CadService) -> None:
    @mcp.tool()
    def list_block_definitions(
        detail: bool = False,
        name_pattern: str | None = None,
        include_anonymous: bool = False,
        limit: int = 200,
    ) -> dict:
        """List block definitions; use it to identify standard parts, drawing frames, title blocks and external references (xrefs). name_pattern filters by name (case-insensitive, * and ? wildcards). ZWCAD's internal anonymous blocks (dimensions, hatches) are skipped unless include_anonymous=true. detail=true adds each block's contents and returns at most 20 blocks."""
        return invoke(service.list_block_definitions, detail, name_pattern, include_anonymous, limit)

    @mcp.tool()
    def count_block_references(
        scope: str = "all_layouts",
        name_pattern: str | None = None,
        layer: str | None = None,
        by_layer: bool = False,
        include_nested: bool = False,
        limit: int = 100,
        exclude_layers: list[str] | None = None,
    ) -> dict:
        """Count block references per block name, without the row limit of list_block_references; use it for quantity take-offs such as luminaires or other symbols. name_pattern filters by block name (case-insensitive, * and ? wildcards, for example *LIGHT*); layer keeps only references shown on that layer; by_layer=true adds a per-layer breakdown; exclude_layers leaves out references shown on those layers (patterns allowed), for example the sample symbols of a legend, and reports how many were left out. include_nested=true also counts references that sit inside other blocks (for example objects pasted as a block), once for every placed copy of the containing block; with it, layer, by_layer and exclude_layers apply to the nested references too (a nested symbol on layer 0 takes the layer of the block that holds it). This is slower, and when complete or nested_complete is false, call again to continue. Returns the most used blocks first, up to limit."""
        return invoke(
            service.count_block_references,
            scope,
            name_pattern,
            layer,
            by_layer,
            include_nested,
            limit,
            exclude_layers,
        )

    @mcp.tool()
    def list_block_references(
        scope: str = "all_layouts",
        block_name: str | None = None,
        has_attributes: bool | None = None,
        limit: int = 200,
        include_nested: bool = False,
    ) -> dict:
        """Query the actual block references in model space or layouts, optionally filtered by block name and by whether they have attributes. include_nested=true also lists references that sit inside other blocks, one row per visible occurrence, each with its real position in the drawing, the layer it is shown on, the blocks that contain it and its path of handles; block_name then accepts * and ? wildcards, has_attributes cannot be used, and when complete is false, call again to continue."""
        return invoke(
            service.list_block_references,
            scope,
            block_name,
            has_attributes,
            limit,
            include_nested,
        )

    @mcp.tool()
    def rename_block(
        old_name: str,
        new_name: str,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        """Rename a block definition, for example '392 - LIGHT' to '392 - SV'. Every reference follows automatically, including references inside other blocks; geometry, positions and counts do not change. dry_run=true only previews; the rename is applied only with dry_run=false and confirm=true."""
        return invoke(service.rename_block, old_name, new_name, dry_run, confirm)

    @mcp.tool()
    def replace_block_references(
        old_name: str,
        new_name: str,
        where: str = "direct",
        scope: str = "all_layouts",
        layer: str | None = None,
        handles: list[str] | None = None,
        inside_blocks: list[str] | None = None,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        """Replace references to block old_name with the existing block new_name, keeping each reference's position, rotation, scale and layer. where='direct' changes references placed directly in the drawing (limit them with scope, layer or handles); where='nested' changes references inside other block definitions, which changes every placed copy of those blocks (limit them with inside_blocks); where='all' does both. Attribute values are not carried over. dry_run=true only previews and reports what would change; for nested replacement repeat the preview until nested_complete is true. Changes are applied only with dry_run=false and confirm=true."""
        return invoke(
            service.replace_block_references,
            old_name,
            new_name,
            where,
            scope,
            layer,
            handles,
            inside_blocks,
            dry_run,
            confirm,
        )

    @mcp.tool()
    def get_block_attributes(handles: list[str]) -> dict:
        """Read attribute TAGs and text for a batch of block references by handle; suited to checking title blocks in the ZWCAD Standard edition."""
        return invoke(service.get_block_attributes, handles)

    @mcp.tool()
    def update_block_attributes(
        updates: list[BlockAttributePatch],
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        """Change attribute values by TAG for a batch of block references by handle; dry_run=true only previews and reports TAGs that do not exist, and changes are applied and read back for verification only with dry_run=false and confirm=true."""
        return invoke(service.update_block_attributes, updates, dry_run, confirm)

    @mcp.tool()
    def insert_blocks_batch(
        blocks: list[dict],
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        """Insert existing block definitions in bulk, optionally filling in their attributes; dry_run=true only previews, and blocks are inserted only with dry_run=false and confirm=true."""
        return invoke(service.insert_blocks, blocks, dry_run, confirm)
