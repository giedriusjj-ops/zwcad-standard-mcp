from __future__ import annotations

from typing import Any

from zwcad_standard_mcp.services import CadService

from .common import invoke


def register_system_tools(mcp: Any, service: CadService) -> None:
    @mcp.tool()
    def diagnose_cad() -> dict:
        """Diagnose the ZWCAD COM connection, the current drawing and the MCP write policy; use it to troubleshoot 'the AI cannot connect to CAD'."""
        return invoke(service.diagnose_cad)

    @mcp.tool()
    def get_cad_app_info() -> dict:
        """Get the running ZWCAD program's version, install path and visibility state."""
        return invoke(service.get_app_info)

    @mcp.tool()
    def audit_drawing(sample_limit: int = 30) -> dict:
        """Quickly take stock of the whole drawing: entity types, layer distribution, block references, layout count and a small sample of objects."""
        return invoke(service.audit_drawing, sample_limit)
