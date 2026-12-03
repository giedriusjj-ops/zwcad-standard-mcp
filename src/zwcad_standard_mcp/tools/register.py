from __future__ import annotations

from typing import Any

from zwcad_standard_mcp.services import CadService, LightingService

from .block_tools import register_block_tools
from .document_tools import register_document_tools
from .drawing_tools import register_drawing_tools
from .entity_tools import register_entity_tools
from .file_management_tools import register_file_management_tools
from .layer_tools import register_layer_tools
from .layout_tools import register_layout_tools
from .lighting_tools import register_lighting_tools
from .system_tools import register_system_tools


TOOL_SETS = ("all", "lighting")
# What the lighting tools need around them: is ZWCAD reachable, which drawings are
# open, and the names of layers, layouts and blocks. None of these changes a drawing.
LIGHTING_SUPPORT = frozenset(
    {
        "diagnose_cad",
        "get_current_document",
        "list_documents",
        "list_layers",
        "list_layouts",
        "list_block_definitions",
        "count_block_references",
        "list_block_references",
    }
)


class _Only:
    """Stands between the tool modules and the server: only the named tools are passed on."""

    def __init__(self, mcp: Any, names: frozenset[str]) -> None:
        self._mcp = mcp
        self._names = names
        self.passed_on: set[str] = set()

    def tool(self, *arguments: Any, **options: Any):
        def decide(function):
            if function.__name__ not in self._names:
                return function
            self.passed_on.add(function.__name__)
            return self._mcp.tool(*arguments, **options)(function)

        return decide


def register_all_tools(mcp: Any, service: CadService) -> None:
    """Offer the tools of the chosen tool set (ZWCAD_MCP_TOOLS): everything, or lighting work only."""
    tool_set = service.settings.tool_set
    if tool_set not in TOOL_SETS:
        raise ValueError(f"ZWCAD_MCP_TOOLS must be one of {', '.join(TOOL_SETS)}, not {tool_set!r}.")
    if tool_set == "lighting":
        only = _Only(mcp, LIGHTING_SUPPORT)
        for register in (
            register_system_tools,
            register_document_tools,
            register_layer_tools,
            register_layout_tools,
            register_block_tools,
        ):
            register(only, service)
        missing = LIGHTING_SUPPORT - only.passed_on
        if missing:
            raise RuntimeError(f"the lighting tool set names tools that do not exist: {', '.join(sorted(missing))}")
        register_lighting_tools(mcp, LightingService(service.adapter, service.settings, service))
        return
    register_system_tools(mcp, service)
    register_document_tools(mcp, service)
    register_file_management_tools(mcp, service)
    register_layer_tools(mcp, service)
    register_entity_tools(mcp, service)
    register_drawing_tools(mcp, service)
    register_layout_tools(mcp, service)
    register_block_tools(mcp, service)
    register_lighting_tools(mcp, LightingService(service.adapter, service.settings, service))
