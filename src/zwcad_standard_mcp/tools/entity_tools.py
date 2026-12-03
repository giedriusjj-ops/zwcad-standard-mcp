from __future__ import annotations

from typing import Any

from zwcad_standard_mcp.models import EntityPropertyPatch, EntityQuerySpec, TransformRequest
from zwcad_standard_mcp.services import CadService

from .common import invoke


def register_entity_tools(mcp: Any, service: CadService) -> None:
    @mcp.tool()
    def get_selected_entities(limit: int = 200) -> dict:
        """Read the entities the user has preselected in ZWCAD; returns the entity list, the selected handles, the merged bounding box, the space they are in and whether the selection is empty."""
        return invoke(service.get_selected_entities, limit)

    @mcp.tool()
    def query_entities(query: EntityQuerySpec) -> dict:
        """Query objects by space, entity type, layer, text content or block name; suited to bulk checking and locating."""
        return invoke(service.query_entities, query)

    @mcp.tool()
    def get_entity_details(handles: list[str]) -> dict:
        """Read geometry, common properties, bounding box and block attributes for a batch of entities by handle."""
        return invoke(service.get_entity_details, handles)

    @mcp.tool()
    def update_entity_properties(
        patch: EntityPropertyPatch,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        """Change the layer, color, linetype, lineweight or visibility of entities in bulk; dry_run=true only previews, and changes are applied only with dry_run=false and confirm=true."""
        return invoke(service.update_entity_properties, patch, dry_run, confirm)

    @mcp.tool()
    def normalize_selected_entities(
        target_layer: str | None = None,
        set_color_bylayer: bool = True,
        set_linetype_bylayer: bool = True,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        """Move the currently selected objects onto a target layer and optionally set their color and linetype to ByLayer; fixes messy properties in imported drawings. dry_run=true only previews; changes are applied only with dry_run=false and confirm=true."""
        return invoke(
            service.normalize_selected_entities,
            target_layer,
            set_color_bylayer,
            set_linetype_bylayer,
            dry_run,
            confirm,
        )

    @mcp.tool()
    def transform_entities(request: TransformRequest, dry_run: bool = True, confirm: bool = False) -> dict:
        """Move, copy, rotate, scale or mirror entities in bulk; dry_run=true only previews, and changes are applied only with dry_run=false and confirm=true. Angles are in radians."""
        return invoke(service.transform_entities, request, dry_run, confirm)

    @mcp.tool()
    def delete_entities(
        handles: list[str],
        dry_run: bool = True,
        confirm: bool = False,
        second_confirm: bool = False,
    ) -> dict:
        """Delete objects in bulk. You must preview with dry_run=true first, then execute with dry_run=false, confirm=true and second_confirm=true (double confirmation)."""
        return invoke(service.delete_entities, handles, dry_run, confirm, second_confirm)
