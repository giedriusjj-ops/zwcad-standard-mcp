"""Lighting tools on the fake adapter: areas, per-room counts, lengths."""

from __future__ import annotations

import math

import pytest

from zwcad_standard_mcp.adapters.fake import FakeCadAdapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.errors import ValidationError
from zwcad_standard_mcp.services import CadService, LightingService


def reference(handle: str, name: str, layer: str, at: tuple[float, float], **extra: object) -> dict:
    return {
        "handle": handle,
        "object_name": "AcDbBlockReference",
        "entity_type": "block_reference",
        "layer": layer,
        "layout": "Model",
        "block_name": name,
        "has_attributes": False,
        "insertion_point": [at[0], at[1], 0.0],
        **extra,
    }


def box(handle: str, layer: str, x0: float, y0: float, x1: float, y1: float, closed: bool = True) -> dict:
    return {
        "handle": handle,
        "layer": layer,
        "closed": closed,
        "vertices": [(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
        "bulges": [0.0, 0.0, 0.0, 0.0],
    }


def build(
    *, allow_write: bool = False, units: int = 6, allowed_dirs: tuple[str, ...] = ()
) -> tuple[LightingService, FakeCadAdapter]:
    """Four luminaires placed directly, and a room block (two luminaires) placed twice.

    Zone Z1 holds three direct luminaires, zone Z2 holds the first room copy;
    the second room copy (turned 90 degrees) and one luminaire lie in no zone.
    """
    adapter = FakeCadAdapter()
    adapter.entities.clear()
    for entity in [
        reference("L1", "LUM-A", "LIGHT", (2, 2)),
        reference("L2", "LUM-A", "LIGHT", (8, 8)),
        reference("L3", "LUM-B", "LIGHT", (5, 5)),
        reference("L4", "LUM-A", "LIGHT", (50, 50)),
        reference("R1", "ROOM", "ROOMS", (20, 0)),
        reference("R2", "ROOM", "ROOMS", (40, 0), rotation=math.pi / 2),
    ]:
        adapter.entities[entity["handle"]] = entity
    adapter.nested_blocks = {"ROOM": {"LUM-A": 1, "LUM-B": 1}}
    adapter.block_contents = {
        "ROOM": [
            {"handle": "r1", "block_name": "LUM-A", "layer": "0", "insertion_point": [1.0, 1.0, 0.0]},
            {"handle": "r2", "block_name": "LUM-B", "layer": "LIGHT", "insertion_point": [3.0, 1.0, 0.0]},
        ]
    }
    adapter.block_definitions = [
        {"name": "LUM-A", "entity_count": 3, "is_layout": False, "is_xref": False},
        {"name": "LUM-B", "entity_count": 3, "is_layout": False, "is_xref": False},
        {"name": "ROOM", "entity_count": 9, "is_layout": False, "is_xref": False, "extents": [[0.0, 0.0], [4.0, 3.0]]},
    ]
    adapter.outlines = [box("Z1", "ZONES", 0, 0, 10, 10), box("Z2", "ZONES", 20, -1, 25, 5)]
    adapter.labels = [
        {"handle": "T1", "layer": "ROOM-NO", "kind": "mtext", "text": r"\A1;101", "position": [9.0, 1.0, 0.0]},
        {"handle": "T2", "layer": "ROOM-NO", "kind": "text", "text": "102", "position": [24.0, 4.0, 0.0]},
        {"handle": "T3", "layer": "COPY-NO", "kind": "text", "text": "K1", "position": [22.0, 2.0, 0.0]},
        {"handle": "T4", "layer": "COPY-NO", "kind": "text", "text": "K2", "position": [38.0, 2.0, 0.0]},
    ]
    adapter.units = units
    settings = Settings(adapter="fake", allow_write=allow_write, max_batch_size=20, allowed_dirs=allowed_dirs)
    cad = CadService(adapter, settings)
    return LightingService(adapter, settings, cad), adapter


def groups(result: dict, key: str) -> dict[str, dict]:
    return {str(group[key]): group for group in result["groups"]}


# --- count_blocks_by_area: outlines ---------------------------------------------


def test_counts_per_outline_add_up_to_the_total() -> None:
    service, _ = build()
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", label_layer="ROOM-NO")
    assert result["success"] is True and result["complete"] is True
    assert result["total"] == 8
    by_area = groups(result, "area")
    assert by_area["Z1"]["counts"] == {"LUM-A": 2, "LUM-B": 1} and by_area["Z1"]["total"] == 3
    assert by_area["Z2"]["counts"] == {"LUM-A": 1, "LUM-B": 1} and by_area["Z2"]["total"] == 2
    assert result["unassigned"]["total"] == 3
    assert result["unassigned"]["counts"] == {"LUM-A": 2, "LUM-B": 1}
    assert result["reconciles"] is True


def test_outlines_are_named_by_the_label_inside_them() -> None:
    service, _ = build()
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", label_layer="ROOM-NO")
    by_area = groups(result, "area")
    assert by_area["Z1"]["label"] == "101"  # formatting code removed
    assert by_area["Z2"]["label"] == "102"


def test_two_labels_in_one_outline_are_listed_not_chosen() -> None:
    service, adapter = build()
    adapter.labels.append({"handle": "T9", "layer": "ROOM-NO", "kind": "text", "text": "KING BED", "position": [1.0, 9.0, 0.0]})
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", label_layer="ROOM-NO")
    zone = groups(result, "area")["Z1"]
    assert zone["label"] is None and sorted(zone["candidates"]) == ["101", "KING BED"]


def test_unassigned_symbols_are_listed_so_they_can_be_found() -> None:
    service, _ = build()
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES")
    samples = {sample["path"]: sample for sample in result["unassigned"]["samples"]}
    assert set(samples) == {"L4", "R2/r1", "R2/r2"}
    assert samples["R2/r1"]["position"] == pytest.approx([39.0, 1.0, 0.0])
    assert samples["R2/r1"]["block_name"] == "LUM-A"


def test_open_polylines_on_the_area_layer_are_reported_as_skipped() -> None:
    service, adapter = build()
    adapter.outlines.append(box("OPEN1", "ZONES", 100, 100, 110, 110, closed=False))
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES")
    assert result["skipped_open_outlines"] == ["OPEN1"]
    assert "OPEN1" not in groups(result, "area")


def test_layer_filters_reach_nested_symbols_and_stay_reconciled() -> None:
    service, _ = build()
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", exclude_layers=["ROOMS"])
    # The LUM-A inside the room is on layer 0, so it shows on the room's layer ROOMS.
    assert result["total"] == 6 and result["excluded_references"] == 2
    assert groups(result, "area")["Z2"]["counts"] == {"LUM-B": 1}
    assert result["reconciles"] is True


def test_no_matching_blocks_is_an_empty_reconciled_result() -> None:
    service, _ = build()
    result = service.count_blocks_by_area(["NOTHING*"], area_layer="ZONES")
    assert result["total"] == 0 and result["unassigned"]["total"] == 0 and result["reconciles"] is True
    assert all(group["total"] == 0 for group in result["groups"])


def test_outline_mode_needs_an_area_layer_with_outlines() -> None:
    service, _ = build()
    with pytest.raises(ValidationError):
        service.count_blocks_by_area(["LUM-*"])
    with pytest.raises(ValidationError):
        service.count_blocks_by_area(["LUM-*"], area_layer="NO-SUCH-LAYER")
    with pytest.raises(ValidationError):
        service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", group_by="floor")
    with pytest.raises(ValidationError):
        service.count_blocks_by_area([], area_layer="ZONES")


# --- count_blocks_by_area: containers ----------------------------------------------


def test_grouping_by_room_block() -> None:
    service, _ = build()
    result = service.count_blocks_by_area(["LUM-*"], group_by="container", container_pattern="ROOM*")
    by_block = groups(result, "container")
    assert by_block["ROOM"]["counts"] == {"LUM-A": 2, "LUM-B": 2}
    assert by_block["ROOM"]["copies"] == 2
    assert result["unassigned"]["total"] == 4  # the four placed directly
    assert result["total"] == 8 and result["reconciles"] is True


def test_grouping_by_placed_copy_names_each_copy_by_the_label_in_its_box() -> None:
    service, _ = build()
    result = service.count_blocks_by_area(
        ["LUM-*"], group_by="container", container_pattern="ROOM*", per_copy=True, label_layer="COPY-NO"
    )
    by_copy = groups(result, "copy")
    assert by_copy["R1"]["label"] == "K1" and by_copy["R1"]["counts"] == {"LUM-A": 1, "LUM-B": 1}
    assert by_copy["R2"]["label"] == "K2"  # the turned copy: its box is turned too
    assert by_copy["R2"]["container"] == "ROOM"
    assert result["reconciles"] is True


def test_a_copy_with_several_labels_in_its_box_is_not_named() -> None:
    service, adapter = build()
    adapter.labels.append({"handle": "T9", "layer": "COPY-NO", "kind": "text", "text": "K1b", "position": [21.0, 1.0, 0.0]})
    result = service.count_blocks_by_area(
        ["LUM-*"], group_by="container", container_pattern="ROOM*", per_copy=True, label_layer="COPY-NO"
    )
    copy = groups(result, "copy")["R1"]
    assert copy["label"] is None and sorted(copy["candidates"]) == ["K1", "K1b"]
    assert copy["position"] == pytest.approx([20.0, 0.0, 0.0])


def test_without_a_container_pattern_the_block_directly_around_the_symbol_is_used() -> None:
    service, adapter = build()
    # A floor block that holds one room block.
    adapter.block_contents["FLOOR"] = [
        {"handle": "f1", "block_name": "ROOM", "layer": "0", "insertion_point": [0.0, 0.0, 0.0]}
    ]
    adapter.nested_blocks["FLOOR"] = {"ROOM": 1}
    adapter.block_definitions.append({"name": "FLOOR", "entity_count": 1, "is_layout": False, "is_xref": False})
    adapter.entities["F1"] = reference("F1", "FLOOR", "0", (100, 100))
    nearest = service.count_blocks_by_area(["LUM-*"], group_by="container")
    assert groups(nearest, "container")["ROOM"]["copies"] == 3
    floors = service.count_blocks_by_area(["LUM-*"], group_by="container", container_pattern="FLOOR")
    assert groups(floors, "container")["FLOOR"]["counts"] == {"LUM-A": 1, "LUM-B": 1}
    assert floors["unassigned"]["total"] == 8 and floors["reconciles"] is True


# --- measure_areas ------------------------------------------------------------------


def test_areas_per_outline_with_labels_and_total() -> None:
    service, _ = build()
    result = service.measure_areas("ZONES", label_layer="ROOM-NO")
    by_handle = {row["handle"]: row for row in result["outlines"]}
    assert by_handle["Z1"]["area_m2"] == pytest.approx(100.0) and by_handle["Z1"]["label"] == "101"
    assert by_handle["Z2"]["area_m2"] == pytest.approx(30.0) and by_handle["Z2"]["perimeter_m"] == pytest.approx(22.0)
    assert result["total_area_m2"] == pytest.approx(130.0)
    assert result["count"] == 2


def test_areas_are_converted_from_the_drawing_unit() -> None:
    service, _ = build(units=4)  # millimetres
    result = service.measure_areas("ZONES")
    assert result["drawing_unit"] == "mm"
    assert result["outlines"][0]["area"] == pytest.approx(100.0)
    assert result["total_area_m2"] == pytest.approx(130.0e-6)


def test_areas_without_a_known_unit_are_given_in_drawing_units_only() -> None:
    service, _ = build(units=0)
    result = service.measure_areas("ZONES")
    assert result["drawing_unit"] is None
    assert "area_m2" not in result["outlines"][0] and "total_area_m2" not in result
    assert result["total_area"] == pytest.approx(130.0)
    stated = service.measure_areas("ZONES", unit="cm")
    assert stated["total_area_m2"] == pytest.approx(130.0e-4)


def test_an_outline_inside_another_is_flagged_and_left_out_of_the_net_total() -> None:
    service, adapter = build()
    adapter.outlines.append(box("Z3", "ZONES", 6, 1, 7, 2))
    result = service.measure_areas("ZONES")
    by_handle = {row["handle"]: row for row in result["outlines"]}
    assert by_handle["Z3"]["inside"] == "Z1" and by_handle["Z1"]["inside"] is None
    assert result["total_area_m2"] == pytest.approx(131.0)
    assert result["total_area_without_inner_m2"] == pytest.approx(130.0)


def test_areas_report_open_polylines_and_need_a_layer_with_outlines() -> None:
    service, adapter = build()
    adapter.outlines.append(box("OPEN1", "ZONES", 100, 100, 110, 110, closed=False))
    assert service.measure_areas("ZONES")["skipped_open_outlines"] == ["OPEN1"]
    with pytest.raises(ValidationError):
        service.measure_areas("NO-SUCH-LAYER")


# --- measure_lengths -----------------------------------------------------------------


def with_routes(adapter: FakeCadAdapter) -> None:
    adapter.linear = [
        {"handle": "C1", "layer": "CABLE", "type": "line", "length": 10.0},
        {"handle": "C2", "layer": "CABLE", "type": "polyline", "length": 5.0},
        {"handle": "C3", "layer": "TRACK", "type": "arc", "length": 2.0},
        {"handle": "C4", "layer": "CABLE", "type": "spline", "length": 99.0},
    ]
    adapter.block_linear = {
        "ROOM": [
            {"handle": "g1", "layer": "CABLE", "type": "line", "length": 2.0},
            {"handle": "g2", "layer": "0", "type": "line", "length": 1.0},
        ]
    }


def lengths(result: dict) -> dict[str, dict]:
    return {row["layer"]: row for row in result["layers"]}


def test_lengths_per_layer_include_geometry_inside_blocks() -> None:
    service, adapter = build()
    with_routes(adapter)
    result = service.measure_lengths()
    by_layer = lengths(result)
    assert result["complete"] is True and result["nested_included"] is True
    assert by_layer["CABLE"]["direct_length"] == pytest.approx(15.0)
    assert by_layer["CABLE"]["nested_length"] == pytest.approx(4.0)  # 2 in each of two room copies
    assert by_layer["CABLE"]["length_m"] == pytest.approx(19.0)
    assert by_layer["CABLE"]["objects"] == 2 + 2
    assert by_layer["TRACK"]["length_m"] == pytest.approx(2.0)
    # A line on layer 0 inside a room block shows on the layer the room is placed on.
    assert by_layer["ROOMS"]["nested_length"] == pytest.approx(2.0)
    assert result["total_length_m"] == pytest.approx(19.0 + 2.0 + 2.0)


def test_scaled_copies_scale_the_length_and_stretched_copies_are_not_measured() -> None:
    service, adapter = build()
    with_routes(adapter)
    adapter.entities["R3"] = reference("R3", "ROOM", "ROOMS", (60, 0), scale=[2.0, 2.0, 2.0])
    adapter.entities["R4"] = reference("R4", "ROOM", "ROOMS", (80, 0), scale=[2.0, 1.0, 1.0])
    result = service.measure_lengths(layer_pattern="CABLE")
    assert lengths(result)["CABLE"]["nested_length"] == pytest.approx(2.0 + 2.0 + 4.0)
    stretched = result["not_measured"]["stretched_blocks"]
    assert [(item["block_name"], item["path"]) for item in stretched] == [("ROOM", "R4")]
    assert set(lengths(result)) == {"CABLE"}


def test_splines_are_counted_as_not_measured() -> None:
    service, adapter = build()
    with_routes(adapter)
    result = service.measure_lengths()
    assert result["not_measured"]["curves"] == {"CABLE": 1}
    assert lengths(result)["CABLE"]["direct_length"] == pytest.approx(15.0)


def test_lengths_can_leave_blocks_out_and_say_so() -> None:
    service, adapter = build()
    with_routes(adapter)
    result = service.measure_lengths(include_nested=False)
    assert result["nested_included"] is False
    assert lengths(result)["CABLE"]["length_m"] == pytest.approx(15.0)
    assert "ROOMS" not in lengths(result)


def test_lengths_in_millimetre_drawings_are_given_in_metres_too() -> None:
    service, adapter = build(units=4)
    with_routes(adapter)
    row = lengths(service.measure_lengths(layer_pattern="TRACK"))["TRACK"]
    assert row["length"] == pytest.approx(2.0) and row["length_m"] == pytest.approx(0.002)


def test_lengths_with_nothing_drawn_are_empty_not_an_error() -> None:
    service, _ = build()
    result = service.measure_lengths()
    assert result["success"] is True and result["layers"] == [] and result["total_length"] == 0.0


# --- findings of the final review -----------------------------------------------------


def test_symbols_in_paper_space_are_not_tested_against_model_outlines() -> None:
    service, adapter = build()
    # Same coordinates as the middle of zone Z1, but drawn on a paper layout.
    adapter.entities["P1"] = reference("P1", "LUM-A", "LIGHT", (5, 5), layout="Layout1")
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", scope="all_layouts")
    assert result["scope"] == "all_layouts"
    assert groups(result, "area")["Z1"]["total"] == 3
    assert result["total"] == 9 and result["unassigned"]["total"] == 4 and result["reconciles"] is True
    assert result["not_in_model_space"] == 1
    assert any(sample["path"] == "P1" and sample["layout"] == "Layout1" for sample in result["unassigned"]["samples"])
    assert any("paper" in warning for warning in result["warnings"])


def test_a_label_on_a_paper_layout_does_not_name_a_model_outline() -> None:
    service, adapter = build()
    adapter.labels.append(
        {"handle": "T8", "layer": "ROOM-NO", "kind": "text", "text": "SHEET", "position": [5.0, 5.0, 0.0], "layout": "Layout1"}
    )
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", label_layer="ROOM-NO", scope="all_layouts")
    assert groups(result, "area")["Z1"]["label"] == "101"


def test_lengths_are_measured_in_model_space_only() -> None:
    service, adapter = build()
    with_routes(adapter)
    with pytest.raises(ValidationError, match="model"):
        service.measure_lengths(scope="paper")
    assert service.measure_lengths(scope="model")["scope"] == "model"


def test_a_label_inside_a_block_with_its_own_base_point_is_where_the_drawing_shows_it() -> None:
    service, adapter = build()
    adapter.outlines.append(box("Z3", "ZONES", 60, 0, 70, 10))
    # The tag block's base point is (100, 0); its text sits one unit right of and above that point.
    adapter.block_definitions.append({"name": "TAG", "entity_count": 1, "is_layout": False, "is_xref": False, "origin": [100.0, 0.0, 0.0]})
    adapter.block_texts = {"TAG": [{"handle": "t1", "layer": "ROOM-NO", "kind": "text", "text": "T-9", "position": [101.0, 1.0, 0.0]}]}
    adapter.entities["G1"] = reference("G1", "TAG", "0", (65, 5))
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", label_layer="ROOM-NO")
    assert groups(result, "area")["Z3"]["label"] == "T-9"


def overlapping_copies(adapter: FakeCadAdapter) -> None:
    """A third room copy whose box (21..25) overlaps the box of copy R1 (20..24)."""
    adapter.entities["R3"] = reference("R3", "ROOM", "ROOMS", (21, 0))
    adapter.labels = []


def test_a_copy_is_named_by_its_own_attribute_even_where_boxes_overlap() -> None:
    service, adapter = build()
    overlapping_copies(adapter)
    for handle, number in (("R1", "K1"), ("R2", "K2"), ("R3", "K3")):
        adapter.entities[handle]["attributes"] = [{"tag": "NO", "text": number, "handle": f"{handle}-no", "layer": "COPY-NO"}]
    result = service.count_blocks_by_area(
        ["LUM-*"], group_by="container", container_pattern="ROOM*", per_copy=True, label_layer="COPY-NO"
    )
    assert {copy: group["label"] for copy, group in groups(result, "copy").items()} == {"R1": "K1", "R2": "K2", "R3": "K3"}


def test_a_label_drawn_inside_the_room_block_names_every_copy_also_where_boxes_overlap() -> None:
    service, adapter = build()
    overlapping_copies(adapter)
    adapter.block_texts = {"ROOM": [{"handle": "n1", "layer": "COPY-NO", "kind": "text", "text": "TYPE-A", "position": [2.0, 1.5, 0.0]}]}
    result = service.count_blocks_by_area(
        ["LUM-*"], group_by="container", container_pattern="ROOM*", per_copy=True, label_layer="COPY-NO"
    )
    assert {copy: group["label"] for copy, group in groups(result, "copy").items()} == {"R1": "TYPE-A", "R2": "TYPE-A", "R3": "TYPE-A"}


def test_a_label_placed_beside_the_copies_still_names_the_copy_whose_box_it_is_in() -> None:
    service, adapter = build()
    adapter.block_texts = {"ROOM": [{"handle": "n1", "layer": "OTHER", "kind": "text", "text": "ignored", "position": [2.0, 1.5, 0.0]}]}
    result = service.count_blocks_by_area(
        ["LUM-*"], group_by="container", container_pattern="ROOM*", per_copy=True, label_layer="COPY-NO"
    )
    assert {copy: group["label"] for copy, group in groups(result, "copy").items()} == {"R1": "K1", "R2": "K2"}


def test_an_outline_drawn_twice_is_measured_once_in_the_net_total() -> None:
    service, adapter = build()
    adapter.outlines.append(box("Z1B", "ZONES", 0, 0, 10, 10))
    result = service.measure_areas("ZONES")
    by_handle = {row["handle"]: row for row in result["outlines"]}
    assert by_handle["Z1B"]["duplicate_of"] == "Z1" and "duplicate_of" not in by_handle["Z1"]
    assert result["total_area_m2"] == pytest.approx(260.0 - 30.0)
    assert result["total_area_without_inner_m2"] == pytest.approx(130.0)
    assert any("drawn twice" in warning for warning in result["warnings"])


def test_symbols_in_an_outline_drawn_twice_are_counted_once_and_the_twin_is_marked() -> None:
    service, adapter = build()
    adapter.outlines.append(box("Z1B", "ZONES", 0, 0, 10, 10))
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES")
    by_area = groups(result, "area")
    assert by_area["Z1"]["total"] == 3 and by_area["Z1B"]["total"] == 0
    assert by_area["Z1B"]["duplicate_of"] == "Z1" and result["reconciles"] is True
    assert any("drawn twice" in warning for warning in result["warnings"])


def test_outlines_that_partly_overlap_are_pointed_out() -> None:
    service, adapter = build()
    adapter.outlines.append(box("ZX", "ZONES", 5, 5, 15, 15))
    areas = service.measure_areas("ZONES")
    by_handle = {row["handle"]: row for row in areas["outlines"]}
    assert by_handle["Z1"]["overlaps"] == ["ZX"] and by_handle["ZX"]["overlaps"] == ["Z1"]
    assert "overlaps" not in by_handle["Z2"]
    assert any("overlap" in warning for warning in areas["warnings"])
    counted = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES")
    assert groups(counted, "area")["ZX"]["overlaps"] == ["Z1"]
    assert any("overlap" in warning for warning in counted["warnings"])


def test_clean_outlines_carry_no_warnings() -> None:
    service, _ = build()
    assert "warnings" not in service.measure_areas("ZONES")
    assert "warnings" not in service.count_blocks_by_area(["LUM-*"], area_layer="ZONES")


def test_what_a_block_array_holds_is_measured_once_and_the_array_is_listed() -> None:
    service, adapter = build()
    with_routes(adapter)
    adapter.entities["R1"]["is_array"] = True
    result = service.measure_lengths(layer_pattern="CABLE")
    assert lengths(result)["CABLE"]["nested_length"] == pytest.approx(4.0)
    assert result["not_measured"]["block_arrays"] == [{"handle": "R1", "block_name": "ROOM"}]
    assert "array" in result["note"] and "rows and columns" in result["note"]


def test_symbols_inside_a_block_array_are_counted_once_and_the_array_is_reported() -> None:
    service, adapter = build()
    adapter.entities["R1"]["is_array"] = True
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES")
    assert result["total"] == 8 and groups(result, "area")["Z2"]["total"] == 2
    assert result["not_expanded"] == [{"handle": "R1", "block_name": "ROOM", "reason": "array"}]
    assert any("rows and columns" in warning for warning in result["warnings"])


def test_circles_are_measured_and_multilines_are_listed_as_not_measured() -> None:
    service, adapter = build()
    adapter.linear = [
        {"handle": "C1", "layer": "LED", "type": "circle", "length": 31.4},
        {"handle": "C2", "layer": "LED", "type": "mline", "length": 7.0},
    ]
    result = service.measure_lengths()
    assert lengths(result)["LED"]["direct_length"] == pytest.approx(31.4)
    assert result["not_measured"]["curves"] == {"LED": 1}
    assert "multilines" in result["note"]
