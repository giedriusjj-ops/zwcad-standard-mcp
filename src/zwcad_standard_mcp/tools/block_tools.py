from __future__ import annotations

from typing import Any

from zwcad_standard_mcp.models import BlockAttributePatch
from zwcad_standard_mcp.services import CadService

from .common import invoke


def register_block_tools(mcp: Any, service: CadService) -> None:
    @mcp.tool()
    def list_block_definitions(detail: bool = False) -> dict:
        """List block definitions; use it to identify standard parts, drawing frames, title blocks and external references (xrefs)."""
        return invoke(service.list_block_definitions, detail)

    @mcp.tool()
    def list_block_references(
        scope: str = "all_layouts",
        block_name: str | None = None,
        has_attributes: bool | None = None,
        limit: int = 200,
    ) -> dict:
        """Query the actual block references in model space or layouts, optionally filtered by block name and by whether they have attributes."""
        return invoke(
            service.list_block_references,
            scope,
            block_name,
            has_attributes,
            limit,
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
