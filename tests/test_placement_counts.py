"""Counting and listing blocks through the placements engine (layer filters reach nested symbols)."""

from __future__ import annotations

import pytest
from test_blocks import build_service, rows

from zwcad_standard_mcp.errors import ValidationError
from zwcad_standard_mcp.services.lighting_service import collect_placements

ROOM_WITH_LAYERS = [
    {"handle": "c1", "block_name": "LUM-A", "layer": "LIGHT", "insertion_point": [1.0, 0.0, 0.0]},
    {"handle": "c2", "block_name": "LUM-A", "layer": "0", "insertion_point": [2.0, 0.0, 0.0]},
    {"handle": "c3", "block_name": "LUM-A", "layer": "0", "insertion_point": [3.0, 0.0, 0.0]},
    {"handle": "c4", "block_name": "FIXTURE-SET", "layer": "0", "insertion_point": [4.0, 0.0, 0.0]},
]


def test_collect_placements_returns_direct_and_nested() -> None:
    _, adapter = build_service()
    result = collect_placements(adapter, "all_layouts", ["LUM-A"])
    assert result["complete"] is True and result["excluded"] == 0
    assert sorted(item.depth for item in result["placements"]) == [0, 0, 0, 1, 1, 1, 1, 1, 1]


def test_collect_placements_filters_by_effective_layer() -> None:
    _, adapter = build_service()
    adapter.block_contents["ROOM-GROUP"] = ROOM_WITH_LAYERS
    adapter.entities["24"]["layer"] = "ROOMS"  # one of the two room groups
    on_light = collect_placements(adapter, "all_layouts", ["LUM-A"], layer="light")
    assert len(on_light["placements"]) == 2 + 2  # two direct, one in each room copy
    on_rooms = collect_placements(adapter, "all_layouts", ["LUM-A"], layer="ROOMS")
    assert len(on_rooms["placements"]) == 2  # the layer-0 symbols of the copy on ROOMS


def test_collect_placements_excludes_layers_and_says_how_many() -> None:
    _, adapter = build_service()
    result = collect_placements(adapter, "all_layouts", ["LUM-A"], exclude_layers=["e-emerg*"])
    assert result["excluded"] == 1
    assert len(result["placements"]) == 8


def test_by_layer_breakdown_includes_nested_symbols_and_adds_up() -> None:
    service, _ = build_service()
    result = service.count_block_references(name_pattern="LUM-A", by_layer=True, include_nested=True)
    row = rows(result)["LUM-A"]
    assert (row["count"], row["nested_count"], row["total_count"]) == (3, 6, 9)
    assert row["layers"] == {"0": 6, "LIGHT": 2, "E-EMERGENCY": 1}
    assert sum(row["layers"].values()) == row["total_count"]
    assert result["complete"] is True and result["nested_complete"] is True


def test_layer_filter_applies_to_nested_symbols() -> None:
    service, adapter = build_service()
    adapter.block_contents["ROOM-GROUP"] = ROOM_WITH_LAYERS
    result = service.count_block_references(name_pattern="LUM-A", layer="LIGHT", include_nested=True)
    row = rows(result)["LUM-A"]
    assert (row["count"], row["nested_count"], row["total_count"]) == (2, 2, 4)


def test_plain_totals_are_the_same_with_and_without_a_breakdown() -> None:
    service, _ = build_service()
    plain = rows(service.count_block_references(include_nested=True))
    detailed = rows(service.count_block_references(include_nested=True, by_layer=True))
    assert {name: row["total_count"] for name, row in plain.items()} == {
        name: row["total_count"] for name, row in detailed.items()
    }
    assert {name: row["count"] for name, row in plain.items()} == {
        name: row["count"] for name, row in detailed.items()
    }


def test_exclude_layers_lowers_the_count_and_reports_it() -> None:
    service, _ = build_service()
    result = service.count_block_references(name_pattern="LUM-A", exclude_layers=["E-EMERGENCY"])
    assert rows(result)["LUM-A"]["count"] == 2
    assert result["excluded_references"] == 1
    nested = service.count_block_references(name_pattern="LUM-A", include_nested=True, exclude_layers=["E-EMERGENCY"])
    assert rows(nested)["LUM-A"]["total_count"] == 8


def test_symbols_inside_an_external_reference_are_shown_separately() -> None:
    service, adapter = build_service()
    for block in adapter.block_definitions:
        if block["name"] == "ROOM-GROUP":
            block["is_xref"] = True
    result = service.count_block_references(name_pattern="LUM-A", include_nested=True, by_layer=True)
    row = rows(result)["LUM-A"]
    assert row["total_count"] == 9 and row["in_xref_count"] == 6


def test_listing_nested_references_gives_position_and_container() -> None:
    service, adapter = build_service()
    adapter.block_contents["ROOM-GROUP"] = ROOM_WITH_LAYERS
    adapter.entities["24"].update(insertion_point=[100.0, 0.0, 0.0])
    result = service.list_block_references("all_layouts", "LUM-A", None, 200, include_nested=True)
    assert result["success"] is True and result["complete"] is True
    assert result["count"] == 9 and result["truncated"] is False
    nested = [row for row in result["data"] if row["nested"]]
    assert len(nested) == 6 and all(row["containers"] == ["ROOM-GROUP"] for row in nested)
    first = next(row for row in nested if row["path"] == "24/c1")
    assert first["position"] == pytest.approx([101.0, 0.0, 0.0])
    assert first["effective_layer"] == "LIGHT" and first["handle"] == "c1"


def test_listing_nested_references_respects_the_limit_but_keeps_the_total() -> None:
    service, _ = build_service()
    result = service.list_block_references("all_layouts", "LUM-A", None, 4, include_nested=True)
    assert len(result["data"]) == 4 and result["count"] == 9 and result["truncated"] is True


def test_listing_nested_references_cannot_filter_by_attributes() -> None:
    service, _ = build_service()
    with pytest.raises(ValidationError):
        service.list_block_references("all_layouts", "LUM-A", True, 10, include_nested=True)


def test_listing_without_nested_is_unchanged() -> None:
    service, _ = build_service()
    result = service.list_block_references("all_layouts", "LUM-A", None, 200)
    assert result["count"] == 3
