"""Working out where every block really is, including blocks inside blocks."""

from __future__ import annotations

import math
from collections.abc import Callable

import pytest

from zwcad_standard_mcp.placements import (
    Definition,
    Placement,
    Reference,
    expand_placements,
    relevant_blocks,
)


def named(*names: str) -> Callable[[str], bool]:
    wanted = {name.lower() for name in names}
    return lambda name: name.lower() in wanted


def drawing() -> tuple[list[Reference], dict[str, Definition]]:
    """One direct luminaire and a room block placed twice, the second copy turned 90 degrees."""
    room = Definition(
        "ROOM",
        references=(
            Reference("r1", "LUM-A", "0", insertion=(1.0, 0.0, 0.0)),
            Reference("r2", "LUM-A", "LIGHT", insertion=(0.0, 2.0, 0.0)),
            Reference("s1", "SET", "0", insertion=(10.0, 0.0, 0.0)),
        ),
    )
    fixture_set = Definition("SET", references=(Reference("b1", "LUM-B", "0", insertion=(0.0, 1.0, 0.0)),))
    top = [
        Reference("T1", "LUM-A", "LIGHT", insertion=(5.0, 5.0, 0.0)),
        Reference("T2", "ROOM", "ROOMS", insertion=(100.0, 0.0, 0.0)),
        Reference("T3", "ROOM", "0", insertion=(200.0, 0.0, 0.0), rotation=math.pi / 2),
    ]
    return top, {"ROOM": room, "SET": fixture_set}


def xy(placement: Placement) -> tuple[float, float]:
    return (round(placement.position[0], 6), round(placement.position[1], 6))


def test_positions_of_direct_and_nested_blocks() -> None:
    top, definitions = drawing()
    placements, not_expanded = expand_placements(top, definitions, named("LUM-A"))
    assert not_expanded == []
    assert sorted(xy(item) for item in placements) == [
        (5.0, 5.0),
        (100.0, 2.0),
        (101.0, 0.0),
        (198.0, 0.0),
        (200.0, 1.0),
    ]


def test_effective_layer_comes_from_the_nearest_container_not_on_layer_zero() -> None:
    top, definitions = drawing()
    placements, _ = expand_placements(top, definitions, named("LUM-A"))
    by_position = {xy(item): item for item in placements}
    assert by_position[(5.0, 5.0)].effective_layer == "LIGHT"
    assert by_position[(101.0, 0.0)].effective_layer == "ROOMS"  # own layer 0, room on ROOMS
    assert by_position[(100.0, 2.0)].effective_layer == "LIGHT"  # own layer wins
    assert by_position[(200.0, 1.0)].effective_layer == "0"  # layer 0 all the way up
    assert by_position[(101.0, 0.0)].layer == "0"


def test_two_levels_of_nesting() -> None:
    top, definitions = drawing()
    placements, _ = expand_placements(top, definitions, named("LUM-B"))
    assert sorted(xy(item) for item in placements) == [(110.0, 1.0), (199.0, 10.0)]
    first = min(placements, key=xy)
    assert first.containers == ("ROOM", "SET")
    assert first.handles == ("T2", "s1", "b1")
    assert first.key == "T2/s1/b1"
    assert first.depth == 2
    assert first.effective_layer == "ROOMS"


def test_depth_and_layout_of_a_direct_reference() -> None:
    top, definitions = drawing()
    placements, _ = expand_placements(top, definitions, named("LUM-A"))
    direct = next(item for item in placements if item.handles == ("T1",))
    assert direct.depth == 0 and direct.containers == () and direct.layout == "Model"


def test_rotation_follows_the_container() -> None:
    top, definitions = drawing()
    placements, _ = expand_placements(top, definitions, named("LUM-A"))
    turned = next(item for item in placements if item.handles == ("T3", "r1"))
    assert turned.rotation == pytest.approx(math.pi / 2)


def test_definition_base_point_shifts_its_contents() -> None:
    definitions = {
        "ROOM": Definition(
            "ROOM", origin=(1.0, 1.0, 0.0), references=(Reference("r1", "LUM-A", "0", insertion=(3.0, 1.0, 0.0)),)
        )
    }
    placements, _ = expand_placements([Reference("T", "ROOM", "0", insertion=(10.0, 10.0, 0.0))], definitions, named("LUM-A"))
    assert xy(placements[0]) == (12.0, 10.0)


def test_mirrored_and_scaled_container() -> None:
    definitions = {"ROOM": Definition("ROOM", references=(Reference("r1", "LUM-A", "0", insertion=(2.0, 1.0, 0.0)),))}
    top = [Reference("T", "ROOM", "0", insertion=(10.0, 0.0, 0.0), scale=(-2.0, 2.0, 2.0))]
    placements, _ = expand_placements(top, definitions, named("LUM-A"))
    assert xy(placements[0]) == (6.0, 2.0)
    assert placements[0].mirrored is True
    assert placements[0].scale == pytest.approx(2.0)


def test_contents_of_an_external_reference_are_marked() -> None:
    definitions = {
        "ARCH": Definition("ARCH", is_xref=True, references=(Reference("x1", "LUM-A", "0"),)),
    }
    placements, _ = expand_placements([Reference("T", "ARCH", "0")], definitions, named("LUM-A"))
    assert [item.in_xref for item in placements] == [True]
    direct, _ = expand_placements([Reference("T", "LUM-A", "0")], definitions, named("LUM-A"))
    assert [item.in_xref for item in direct] == [False]


def test_blocks_that_contain_each_other_end_and_are_reported() -> None:
    definitions = {
        "A": Definition("A", references=(Reference("a1", "B", "0"), Reference("a2", "LUM-A", "0"))),
        "B": Definition("B", references=(Reference("b1", "A", "0"),)),
    }
    placements, not_expanded = expand_placements([Reference("T", "A", "0")], definitions, named("LUM-A"))
    assert len(placements) == 1
    assert [(item["block_name"], item["reason"]) for item in not_expanded] == [("A", "circular")]


def test_block_array_is_one_placement_and_reported() -> None:
    top = [Reference("T", "LUM-A", "LIGHT", is_array=True)]
    placements, not_expanded = expand_placements(top, {}, named("LUM-A"))
    assert len(placements) == 1
    assert not_expanded == [{"handle": "T", "block_name": "LUM-A", "reason": "array"}]


def test_block_without_a_known_definition_is_still_counted() -> None:
    placements, not_expanded = expand_placements([Reference("T", "LUM-A", "LIGHT")], {}, named("LUM-A"))
    assert len(placements) == 1 and not_expanded == []


def test_definition_names_are_matched_without_regard_to_case() -> None:
    definitions = {"Room": Definition("Room", references=(Reference("r1", "LUM-A", "0"),))}
    placements, _ = expand_placements([Reference("T", "ROOM", "0")], definitions, named("LUM-A"))
    assert len(placements) == 1 and placements[0].containers == ("Room",)


def test_container_that_is_itself_wanted_is_counted_and_expanded() -> None:
    top, definitions = drawing()
    placements, _ = expand_placements(top, definitions, lambda name: True)
    names = sorted(item.block_name for item in placements)
    assert names == ["LUM-A"] * 5 + ["LUM-B"] * 2 + ["ROOM"] * 2 + ["SET"] * 2


def test_relevant_blocks_are_the_wanted_ones_and_everything_that_contains_them() -> None:
    children = {"ROOM": ["LUM-A", "SET"], "SET": ["LUM-B"], "OTHER": ["CHAIR"]}
    assert relevant_blocks(children, named("LUM-B")) == {"LUM-B", "SET", "ROOM"}
    assert relevant_blocks(children, named("nothing")) == set()


def test_relevant_blocks_survive_circular_definitions() -> None:
    children = {"A": ["B"], "B": ["A", "LUM-A"]}
    assert relevant_blocks(children, named("LUM-A")) == {"LUM-A", "A", "B"}


def test_what_a_block_array_holds_is_followed_once() -> None:
    # An array (MINSERT) shows its block in rows and columns; only the first copy can be located,
    # so its contents are counted once there and the array is reported.
    top = [Reference("T", "ROW", "0", insertion=(100.0, 0.0, 0.0), is_array=True)]
    definitions = {"ROW": Definition("ROW", references=(Reference("C", "LUM-A", "LIGHT", insertion=(5.0, 0.0, 0.0)),))}
    placements, not_expanded = expand_placements(top, definitions, named("LUM-A"))
    assert [(item.block_name, item.position, item.key) for item in placements] == [("LUM-A", (105.0, 0.0, 0.0), "T/C")]
    assert not_expanded == [{"handle": "T", "block_name": "ROW", "reason": "array"}]
