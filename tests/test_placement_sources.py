"""The raw data an adapter hands to the placements engine (fake adapter)."""

from __future__ import annotations

import math

import pytest
from test_blocks import build_service

from zwcad_standard_mcp.errors import ValidationError
from zwcad_standard_mcp.placements import expand_placements, pattern_matcher


def test_pattern_matcher_accepts_any_of_several_patterns() -> None:
    matches = pattern_matcher(["lum-*", "spot?"])
    assert matches("LUM-A") and matches("Spot1")
    assert not matches("SPOT") and not matches("ROOM")


def test_pattern_matcher_without_patterns_accepts_everything() -> None:
    assert pattern_matcher([])("anything") and pattern_matcher(None)("anything")


def test_pattern_matcher_treats_other_characters_literally() -> None:
    matches = pattern_matcher(["392 - LIGHT", "A$C[1]"])
    assert matches("392 - light") and matches("a$c[1]")
    assert not matches("392 X LIGHT") and not matches("A$C1")


def test_sources_hold_only_what_the_wanted_blocks_need() -> None:
    _, adapter = build_service()
    sources = adapter.block_placement_sources("all_layouts", ["LUM-A"])
    assert sources["complete"] is True
    assert sorted(reference.name for reference in sources["top"]) == ["LUM-A", "LUM-A", "LUM-A", "ROOM-GROUP", "ROOM-GROUP"]
    assert set(sources["definitions"]) == {"ROOM-GROUP", "LUM-A"}  # the container, and the block itself
    assert sources["definitions"]["LUM-A"].references == ()
    inside = sources["definitions"]["ROOM-GROUP"].references
    assert [reference.name for reference in inside] == ["LUM-A", "LUM-A", "LUM-A"]
    assert len({reference.handle for reference in inside}) == 3


def test_sources_follow_containers_inside_containers() -> None:
    _, adapter = build_service()
    sources = adapter.block_placement_sources("all_layouts", ["lum-b"])
    assert set(sources["definitions"]) == {"ROOM-GROUP", "FIXTURE-SET", "Lum-B"}
    assert [reference.name for reference in sources["definitions"]["ROOM-GROUP"].references] == ["FIXTURE-SET"]
    placements, _ = expand_placements(sources["top"], sources["definitions"], pattern_matcher(["lum-b"]))
    # One placed directly, two in each of the two room groups.
    assert sorted(item.depth for item in placements) == [0, 2, 2, 2, 2]


def test_sources_without_patterns_cover_every_block() -> None:
    _, adapter = build_service()
    sources = adapter.block_placement_sources("all_layouts", [])
    assert len(sources["top"]) == 7  # the sample title block and the six added references
    placements, _ = expand_placements(sources["top"], sources["definitions"], pattern_matcher([]))
    assert len(placements) == 7 + 2 * (3 + 1 + 2)


def test_sources_respect_the_scope() -> None:
    _, adapter = build_service()
    paper = adapter.block_placement_sources("paper", [])
    assert [reference.name for reference in paper["top"]] == ["A3_TITLE_BLOCK"]
    with pytest.raises(ValidationError):
        adapter.block_placement_sources("everywhere", [])


def test_sources_carry_the_geometry_given_to_the_fake_drawing() -> None:
    _, adapter = build_service()
    adapter.entities["24"].update(insertion_point=[100.0, 0.0, 0.0], rotation=math.pi / 2, scale=[2.0, 2.0, 2.0])
    adapter.block_contents["ROOM-GROUP"] = [
        {"handle": "c1", "block_name": "LUM-A", "layer": "LIGHT", "insertion_point": [10.0, 0.0, 0.0]},
        {"handle": "c2", "block_name": "LUM-A", "layer": "0", "insertion_point": [0.0, 5.0, 0.0]},
        {"handle": "c3", "block_name": "LUM-A", "layer": "0", "insertion_point": [0.0, 0.0, 0.0]},
        {"handle": "c4", "block_name": "FIXTURE-SET", "layer": "0", "insertion_point": [1.0, 1.0, 0.0]},
    ]
    sources = adapter.block_placement_sources("model", ["LUM-A"])
    placements, _ = expand_placements(sources["top"], sources["definitions"], pattern_matcher(["LUM-A"]))
    from_room = {item.handles[-1]: item for item in placements if item.handles[0] == "24"}
    assert from_room["c1"].position == pytest.approx((100.0, 20.0, 0.0))
    assert from_room["c2"].position == pytest.approx((90.0, 0.0, 0.0))
    assert from_room["c1"].effective_layer == "LIGHT"


def test_renaming_a_block_renames_it_inside_containers_too() -> None:
    service, adapter = build_service(allow_write=True)
    adapter.block_contents["ROOM-GROUP"] = [
        {"handle": "c1", "block_name": "LUM-A", "layer": "0", "insertion_point": [0.0, 0.0, 0.0]},
        {"handle": "c2", "block_name": "LUM-A", "layer": "0", "insertion_point": [1.0, 0.0, 0.0]},
        {"handle": "c3", "block_name": "LUM-A", "layer": "0", "insertion_point": [2.0, 0.0, 0.0]},
        {"handle": "c4", "block_name": "FIXTURE-SET", "layer": "0", "insertion_point": [3.0, 0.0, 0.0]},
    ]
    service.rename_block("LUM-A", "LUM-SV", dry_run=False, confirm=True)
    sources = adapter.block_placement_sources("all_layouts", ["LUM-SV"])
    assert [reference.name for reference in sources["definitions"]["ROOM-GROUP"].references] == ["LUM-SV"] * 3


def test_replacing_nested_references_changes_the_container_contents() -> None:
    service, adapter = build_service(allow_write=True)
    adapter.block_contents["ROOM-GROUP"] = [
        {"handle": "c1", "block_name": "LUM-A", "layer": "0", "insertion_point": [0.0, 0.0, 0.0]},
        {"handle": "c2", "block_name": "LUM-A", "layer": "0", "insertion_point": [1.0, 0.0, 0.0]},
        {"handle": "c3", "block_name": "LUM-A", "layer": "0", "insertion_point": [2.0, 0.0, 0.0]},
        {"handle": "c4", "block_name": "FIXTURE-SET", "layer": "0", "insertion_point": [3.0, 0.0, 0.0]},
    ]
    service.replace_block_references("LUM-A", "Lum-B", where="nested", dry_run=False, confirm=True)
    sources = adapter.block_placement_sources("all_layouts", ["Lum-B"])
    names = sorted(reference.name for reference in sources["definitions"]["ROOM-GROUP"].references)
    assert names == ["FIXTURE-SET", "Lum-B", "Lum-B", "Lum-B"]


def test_a_block_that_holds_no_other_block_still_brings_its_base_point() -> None:
    _, adapter = build_service()
    adapter.block_definitions.append({"name": "TAG", "entity_count": 1, "is_layout": False, "is_xref": True, "origin": [100.0, 0.0, 0.0]})
    adapter.entities["G1"] = {
        "handle": "G1", "object_name": "AcDbBlockReference", "entity_type": "block_reference", "layer": "0",
        "layout": "Model", "block_name": "TAG", "has_attributes": False, "insertion_point": [165.0, 5.0, 0.0],
    }
    sources = adapter.block_placement_sources("model", ["TAG"])
    assert sources["definitions"]["TAG"].origin == (100.0, 0.0, 0.0)
    assert sources["definitions"]["TAG"].is_xref is True and sources["definitions"]["TAG"].references == ()
    placements, _ = expand_placements(sources["top"], sources["definitions"], pattern_matcher(["TAG"]))
    assert placements[0].transform.apply((101.0, 1.0, 0.0)) == pytest.approx((166.0, 6.0, 0.0))


def test_direct_texts_say_which_layout_they_are_on_and_attributes_which_reference_owns_them() -> None:
    _, adapter = build_service()
    adapter.labels = [{"handle": "T1", "layer": "NOTES", "kind": "text", "text": "x", "position": [0.0, 0.0, 0.0], "layout": "Layout1"}]
    found = adapter.list_text_objects("direct", None, None, "all_layouts")["objects"]
    by_handle = {item["handle"]: item for item in found}
    assert by_handle["T1"]["layout"] == "Layout1" and by_handle["T1"]["owner"] is None
    assert by_handle["A1"]["owner"] == "12" and by_handle["A1"]["layout"] == "Layout1"
