"""The tools the server offers: names, wiring to the services, plain descriptions."""

from __future__ import annotations

import asyncio

import pytest

from zwcad_standard_mcp.adapters.fake import FakeCadAdapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.server import SERVER_INSTRUCTIONS, create_server
from zwcad_standard_mcp.services import CadService
from zwcad_standard_mcp.tools import register_all_tools

LIGHTING_TOOLS = {
    "measure_areas",
    "count_blocks_by_area",
    "measure_lengths",
    "export_block_schedule",
    "check_block_rules",
    "fix_block_layers",
    "find_text",
    "replace_text",
    "draw_block_legend",
    "compare_block_placements",
}
TOOL_COUNT = 50
# What the lighting tools need around them: is ZWCAD reachable, which drawings are
# open, and the names of layers, layouts and blocks. None of these changes a drawing.
SUPPORTING_TOOLS = {
    "diagnose_cad",
    "get_current_document",
    "list_documents",
    "list_layers",
    "list_layouts",
    "list_block_definitions",
    "count_block_references",
    "list_block_references",
}


class Recorder:
    """Stands in for the MCP server: keeps every function registered as a tool."""

    def __init__(self) -> None:
        self.tools: dict = {}

    def tool(self):
        def register(function):
            self.tools[function.__name__] = function
            return function

        return register


def registered(adapter: FakeCadAdapter | None = None, **options: object) -> dict:
    settings = Settings(adapter="fake", allow_write=False, **options)
    recorder = Recorder()
    register_all_tools(recorder, CadService(adapter or FakeCadAdapter(), settings))
    return recorder.tools


def test_lighting_tools_are_offered():
    assert LIGHTING_TOOLS <= set(registered())


def test_tool_count_matches_the_documentation():
    assert len(registered()) == TOOL_COUNT


def test_every_tool_has_a_plain_ascii_description():
    for name, function in registered().items():
        description = function.__doc__ or ""
        assert len(description) > 40, name
        assert description.isascii(), name


def test_measure_areas_tool_reaches_the_drawing():
    adapter = FakeCadAdapter()
    adapter.outlines.append(
        {"handle": "A1", "layer": "ZONES", "closed": True, "vertices": [(0, 0), (4, 0), (4, 3), (0, 3)]}
    )
    result = registered(adapter)["measure_areas"](area_layer="ZONES")
    assert result["success"] is True
    assert result["outlines"][0]["area"] == 12.0


def test_tool_errors_come_back_as_a_result_not_an_exception():
    result = registered()["count_blocks_by_area"](name_patterns=[])
    assert result["success"] is False
    assert "name_patterns" in result["error"]


def test_all_tools_are_offered_unless_asked_otherwise():
    assert Settings().tool_set == "all"
    assert len(registered(tool_set="all")) == TOOL_COUNT


def test_lighting_tool_set_offers_the_lighting_tools_and_what_they_need():
    assert set(registered(tool_set="lighting")) == LIGHTING_TOOLS | SUPPORTING_TOOLS


def test_supporting_tools_are_real_tools():
    assert SUPPORTING_TOOLS <= set(registered())
    assert not SUPPORTING_TOOLS & LIGHTING_TOOLS


def test_a_tool_of_the_lighting_tool_set_still_reaches_the_drawing():
    adapter = FakeCadAdapter()
    adapter.outlines.append(
        {"handle": "A1", "layer": "ZONES", "closed": True, "vertices": [(0, 0), (4, 0), (4, 3), (0, 3)]}
    )
    result = registered(adapter, tool_set="lighting")["measure_areas"](area_layer="ZONES")
    assert result["outlines"][0]["area"] == 12.0


def test_an_unknown_tool_set_is_refused_with_the_setting_named():
    with pytest.raises(ValueError, match="ZWCAD_MCP_TOOLS"):
        registered(tool_set="lightning")


def test_tool_set_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("ZWCAD_MCP_TOOLS", " Lighting ")
    assert Settings.from_env().tool_set == "lighting"
    monkeypatch.delenv("ZWCAD_MCP_TOOLS")
    assert Settings.from_env().tool_set == "all"


def test_the_server_offers_only_the_chosen_tool_set():
    server = create_server(Settings(adapter="fake", tool_set="lighting"))
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == LIGHTING_TOOLS | SUPPORTING_TOOLS


def test_lighting_instructions_do_not_promise_tools_that_are_not_offered():
    lighting = create_server(Settings(adapter="fake", tool_set="lighting")).instructions
    everything = create_server(Settings(adapter="fake")).instructions
    assert everything == SERVER_INSTRUCTIONS
    assert "plotting" in everything
    for missing in ("plotting", "drafting", "normalizing"):
        assert missing not in lighting, missing
    assert lighting.isascii()
    # The safety rules are the same in both.
    rules = SERVER_INSTRUCTIONS[SERVER_INSTRUCTIONS.index("Safety rules:") :]
    assert lighting.endswith(rules)
    assert "luminaire" in lighting
