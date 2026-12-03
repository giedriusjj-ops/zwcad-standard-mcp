"""draw_block_legend on the fake adapter."""

from __future__ import annotations

import pytest
from test_lighting_service import build, reference

from zwcad_standard_mcp.errors import ReadOnlyDocumentError, ValidationError, WriteDisabledError

AT = [200.0, 50.0]


def drawing(*, allow_write: bool = False):
    service, adapter = build(allow_write=allow_write)
    adapter.get_drawing_extents = lambda: {"min": [0.0, 0.0, 0.0], "max": [100.0, 60.0, 0.0]}
    return service, adapter


def totals(service, **arguments) -> dict:
    result = service.cad.count_block_references("model", "LUM-*", None, False, True, 100, **arguments)
    return {row["block_name"]: row["total_count"] for row in result["data"]}


# --- preview ---------------------------------------------------------------------------


def test_preview_rows_equal_the_counts_with_nested_included() -> None:
    service, adapter = drawing()
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT)
    assert result["success"] is True and result["dry_run"] is True and result["complete"] is True
    assert result["rows"] == [["Legend"], ["Block", "Quantity"], ["LUM-A", "5"], ["LUM-B", "3"], ["Total", "8"]]
    assert result["quantities"] == {"LUM-A": 5, "LUM-B": 3} and result["total"] == 8
    assert result["insertion_point"] == [200.0, 50.0, 0.0]
    assert result["layer"] == "MCP-LEGEND" and result["layer_exists"] is False
    assert adapter.tables == []


def test_title_and_descriptions() -> None:
    service, _ = drawing()
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, title="Šviestuvai", descriptions={"lum-b": "Wall light"})
    assert result["rows"] == [
        ["Šviestuvai"],
        ["Block", "Description", "Quantity"],
        ["LUM-A", "", "5"],
        ["LUM-B", "Wall light", "3"],
        ["Total", "", "8"],
    ]


def test_without_a_point_the_preview_proposes_one_right_of_the_drawing() -> None:
    service, _ = drawing()
    result = service.draw_block_legend(["LUM-*"], text_height=10.0)
    assert result["insertion_point"] is None
    x, y, z = result["proposed_insertion_point"]
    assert x > 100.0 and y == 60.0 and z == 0.0
    assert "insertion_point" in result["note"]


def test_the_table_size_follows_the_text_height() -> None:
    service, _ = drawing()
    small = service.draw_block_legend(["LUM-*"], insertion_point=AT, text_height=10.0)
    large = service.draw_block_legend(["LUM-*"], insertion_point=AT, text_height=20.0)
    assert len(small["column_widths"]) == 2
    assert large["column_widths"] == [width * 2 for width in small["column_widths"]]
    assert large["row_height"] == small["row_height"] * 2


def test_symbols_on_the_legend_layer_are_not_counted() -> None:
    service, adapter = drawing()
    adapter.entities["S1"] = reference("S1", "LUM-A", "MCP-LEGEND", (300, 0))
    adapter.entities["S2"] = reference("S2", "LUM-B", "OLD-LEGEND", (300, 10))
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, exclude_layers=["OLD-*"])
    assert result["quantities"] == {"LUM-A": 5, "LUM-B": 3}
    assert result["excluded_references"] == 2


@pytest.mark.parametrize(
    "arguments",
    [
        {"name_patterns": []},
        {"name_patterns": ["LUM-*"], "text_height": 0},
        {"name_patterns": ["LUM-*"], "text_height": float("nan")},
        {"name_patterns": ["LUM-*"], "insertion_point": [1.0]},
        {"name_patterns": ["LUM-*"], "insertion_point": ["a", "b"]},
        {"name_patterns": ["LUM-*"], "layer": "LEG*"},
        {"name_patterns": ["LUM-*"], "layer": " "},
        {"name_patterns": ["LUM-*"], "title": " "},
    ],
)
def test_arguments_are_checked(arguments) -> None:
    service, _ = drawing()
    with pytest.raises(ValidationError):
        service.draw_block_legend(**arguments)


def test_preview_says_when_the_drawing_was_not_read_to_the_end() -> None:
    service, adapter = drawing()
    adapter.block_placement_sources = lambda scope, patterns: {"top": [], "definitions": {}, "complete": False, "definitions_scanned": 1}
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT)
    assert result["complete"] is False and "rows" not in result


# --- execution -------------------------------------------------------------------------


def test_nothing_is_drawn_without_a_point() -> None:
    service, adapter = drawing(allow_write=True)
    with pytest.raises(ValidationError, match="insertion_point"):
        service.draw_block_legend(["LUM-*"], dry_run=False, confirm=True)
    assert adapter.tables == []


def test_nothing_is_drawn_without_the_write_switch() -> None:
    service, adapter = drawing(allow_write=False)
    with pytest.raises(WriteDisabledError):
        service.draw_block_legend(["LUM-*"], insertion_point=AT, dry_run=False, confirm=True)
    assert adapter.tables == []


def test_nothing_is_drawn_without_confirmation() -> None:
    service, adapter = drawing(allow_write=True)
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, dry_run=False)
    assert result.get("allowed") is False and result.get("requires_confirmation") is True
    assert adapter.tables == []


def test_a_read_only_drawing_is_not_changed() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.document["readonly"] = True
    with pytest.raises(ReadOnlyDocumentError):
        service.draw_block_legend(["LUM-*"], insertion_point=AT, dry_run=False, confirm=True)


def test_an_unfinished_count_draws_nothing() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.block_placement_sources = lambda scope, patterns: {"top": [], "definitions": {}, "complete": False, "definitions_scanned": 1}
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, dry_run=False, confirm=True)
    assert result["success"] is False and result["complete"] is False
    assert adapter.tables == []


def test_an_empty_legend_is_not_drawn() -> None:
    service, adapter = drawing(allow_write=True)
    preview = service.draw_block_legend(["NOTHING*"], insertion_point=AT)
    assert preview["total"] == 0 and "No block" in preview["note"]
    with pytest.raises(ValidationError, match="No block"):
        service.draw_block_legend(["NOTHING*"], insertion_point=AT, dry_run=False, confirm=True)
    assert adapter.tables == []


def test_the_table_is_drawn_with_the_previewed_rows_on_its_own_layer() -> None:
    service, adapter = drawing(allow_write=True)
    preview = service.draw_block_legend(["LUM-*"], insertion_point=AT, text_height=10.0)
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, text_height=10.0, dry_run=False, confirm=True)
    assert result["success"] is True and result["dry_run"] is False
    assert len(adapter.tables) == 1
    table = adapter.tables[0]
    assert result["result"] == {"table_handle": table["handle"], "symbol_handles": []}
    assert table["rows"] == preview["rows"] and table["layer"] == "MCP-LEGEND"
    assert table["insertion"] == (200.0, 50.0, 0.0) and table["text_height"] == 10.0
    assert table["column_widths"] == preview["column_widths"] and table["row_height"] == preview["row_height"]
    assert "MCP-LEGEND" in {item["name"] for item in adapter.list_layers(False)}
    assert adapter.undo_depth == 0


def test_drawing_the_legend_does_not_change_any_count() -> None:
    service, _ = drawing(allow_write=True)
    before = totals(service)
    service.draw_block_legend(["LUM-*"], insertion_point=AT, dry_run=False, confirm=True)
    assert totals(service) == before


def test_sample_symbols_are_drawn_only_on_request_and_come_with_a_warning() -> None:
    service, adapter = drawing(allow_write=True)
    before = totals(service)
    preview = service.draw_block_legend(["LUM-*"], insertion_point=AT, include_symbols=True)
    assert preview["rows"][1] == ["Symbol", "Block", "Quantity"]
    assert any("exclude_layers" in warning for warning in preview["warnings"])
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, include_symbols=True, dry_run=False, confirm=True)
    handles = result["result"]["symbol_handles"]
    assert len(handles) == 2
    assert {adapter.entities[handle]["block_name"] for handle in handles} == {"LUM-A", "LUM-B"}
    assert {adapter.entities[handle]["layer"] for handle in handles} == {"MCP-LEGEND"}
    assert any("exclude_layers" in warning for warning in result["warnings"])
    # The samples are block references: counted unless the legend layer is left out.
    assert totals(service) == {"LUM-A": before["LUM-A"] + 1, "LUM-B": before["LUM-B"] + 1}
    assert totals(service, exclude_layers=["MCP-LEGEND"]) == before
    # A second legend still shows the real quantities.
    again = service.draw_block_legend(["LUM-*"], insertion_point=AT)
    assert again["quantities"] == {"LUM-A": 5, "LUM-B": 3}


def test_rows_are_in_name_order_whatever_the_quantities() -> None:
    service, adapter = drawing()
    for number in range(6):
        adapter.entities[f"X{number}"] = reference(f"X{number}", "LUM-B", "LIGHT", (60 + number, 0))
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT)
    assert result["rows"][2:] == [["LUM-A", "5"], ["LUM-B", "9"], ["Total", "14"]]
    assert list(result["quantities"]) == ["LUM-A", "LUM-B"]


def test_symbols_left_out_of_the_quantities_are_mentioned() -> None:
    service, adapter = drawing()
    adapter.entities["S1"] = reference("S1", "LUM-A", "MCP-LEGEND", (300, 0))
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT)
    assert result["excluded_references"] == 1
    assert any("left out" in warning for warning in result["warnings"])


def test_the_symbol_column_names_the_block_to_draw_beside_each_row() -> None:
    service, adapter = drawing(allow_write=True)
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, include_symbols=True, dry_run=False, confirm=True)
    assert result["rows"] == [["Legend"], ["Symbol", "Block", "Quantity"], ["", "LUM-A", "5"], ["", "LUM-B", "3"], ["", "Total", "8"]]
    assert adapter.tables[0]["symbols"] == [None, None, "LUM-A", "LUM-B", None]
    assert len(result["column_widths"]) == 3


def test_a_symbol_that_cannot_be_drawn_is_reported_and_the_table_stays() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.uninsertable = {"LUM-B"}
    result = service.draw_block_legend(["LUM-*"], insertion_point=AT, include_symbols=True, dry_run=False, confirm=True)
    assert len(adapter.tables) == 1 and len(result["result"]["symbol_handles"]) == 1
    assert [item["block_name"] for item in result["result"]["symbols_failed"]] == ["LUM-B"]
    assert any("LUM-B" in warning for warning in result["warnings"])


def test_description_keys_must_be_text() -> None:
    service, _ = drawing()
    with pytest.raises(ValidationError):
        service.draw_block_legend(["LUM-*"], insertion_point=AT, descriptions={"LUM-A": 5})
