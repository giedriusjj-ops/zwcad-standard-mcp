from __future__ import annotations

from typing import Any

from zwcad_standard_mcp.services import CadService

from .common import invoke


def register_document_tools(mcp: Any, service: CadService) -> None:
    @mcp.tool()
    def get_current_document() -> dict:
        """Read the current DWG's name, path, saved state, read-only state and active layout."""
        return invoke(service.get_current_document)

    @mcp.tool()
    def list_documents() -> dict:
        """List all drawings open in the current ZWCAD process."""
        return invoke(service.list_documents)

    @mcp.tool()
    def activate_document(name: str) -> dict:
        """Switch to the open drawing with the given name."""
        return invoke(service.activate_document, name)

    @mcp.tool()
    def save_document(file_path: str | None = None, confirm: bool = False) -> dict:
        """Save the current drawing to file_path (required: a .dwg/.dxf/.dwt path inside an allowed folder). Refused by default; pass confirm=true only after the user has confirmed the path."""
        return invoke(service.save_document, file_path, confirm)
