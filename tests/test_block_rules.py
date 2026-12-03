"""Rule checks on placed symbols. No ZWCAD needed."""

from __future__ import annotations

import pytest

from zwcad_standard_mcp.block_rules import check_rules, normalize_rules
from zwcad_standard_mcp.placements import Definition, Placement, Reference, expand_placements, pattern_matcher

LAYERS = {
    "light": {"on": True, "frozen": False},
    "rooms": {"on": True, "frozen": False},
    "off": {"on": False, "frozen": False},
    "frozen": {"on": True, "frozen": True},
    "0": {"on": True, "frozen": False},
}


def placed(name: str, x: float, y: float, handle: str, **changes: object) -> Placement:
    values: dict = {
        "block_name": name,
        "position": (float(x), float(y), 0.0),
        "rotation": 0.0,
        "mirrored": False,
        "scale": 1.0,
        "layer": "LIGHT",
        "effective_layer": "LIGHT",
        "containers": (),
        "handles": (handle,),
        "layout": "Model",
        "in_xref": False,
    }
    values.update(changes)
    return Placement(**values)


def check(placements: list[Placement], *rules: dict) -> list[dict]:
    return check_rules(placements, normalize_rules(list(rules)), LAYERS)


# --- the layers of the containers travel with each placement ---------------------------


def test_placements_remember_the_layers_of_their_containers() -> None:
    top = [Reference(handle="T", name="ROOM", layer="ROOMS")]
    definitions = {"ROOM": Definition(name="ROOM", references=(Reference(handle="n", name="LUM", layer="0"),))}
    placements, _ = expand_placements(top, definitions, pattern_matcher(["LUM", "ROOM"]))
    assert {placement.key: placement.container_layers for placement in placements} == {"T": (), "T/n": ("ROOMS",)}


# --- layer -----------------------------------------------------------------------------


def test_a_symbol_on_the_wrong_layer_is_reported() -> None:
    found = check(
        [placed("LUM", 1, 2, "A"), placed("LUM", 3, 4, "B", layer="WALLS", effective_layer="WALLS")],
        {"type": "layer", "name_pattern": "LUM*", "layers": ["LIGHT"]},
    )
    assert len(found) == 1
    violation = found[0]
    assert violation["rule"] == 1 and violation["type"] == "layer"
    assert violation["block_name"] == "LUM" and violation["handle"] == "B" and violation["path"] == "B"
    assert violation["position"] == [3.0, 4.0, 0.0]
    assert violation["layer"] == "WALLS" and violation["effective_layer"] == "WALLS"
    assert "WALLS" in violation["detail"] and "LIGHT" in violation["detail"]
    assert violation["fix"] == "change the symbol's layer"


def test_several_layers_wildcards_and_letter_case_are_accepted() -> None:
    placements = [
        placed("LUM", 0, 0, "A", layer="light-emergency", effective_layer="light-emergency"),
        placed("LUM", 5, 0, "B", layer="Sockets", effective_layer="Sockets"),
        placed("LUM", 9, 0, "C", layer="CEILING", effective_layer="CEILING"),
    ]
    found = check(placements, {"type": "layer", "name_pattern": "LUM", "layers": ["LIGHT*", "ceiling"]})
    assert [violation["handle"] for violation in found] == ["B"]


def test_only_blocks_matching_the_rule_are_checked() -> None:
    placements = [placed("SOCKET", 0, 0, "A", layer="POWER", effective_layer="POWER")]
    assert check(placements, {"type": "layer", "name_pattern": "LUM*", "layers": ["LIGHT"]}) == []


def test_a_nested_symbol_on_layer_zero_is_wrong_through_its_container() -> None:
    nested = placed(
        "LUM", 0, 0, "n", layer="0", effective_layer="WALLS", containers=("ROOM",), handles=("T", "n"), container_layers=("WALLS",)
    )
    found = check([nested], {"type": "layer", "name_pattern": "LUM", "layers": ["LIGHT"]})
    assert len(found) == 1
    assert found[0]["fix"] == "move the container"
    assert found[0]["containers"] == ["ROOM"] and found[0]["path"] == "T/n" and found[0]["handle"] == "n"


def test_a_nested_symbol_with_its_own_wrong_layer_can_be_fixed_in_the_block() -> None:
    nested = placed(
        "LUM", 0, 0, "n", layer="WALLS", effective_layer="WALLS", containers=("ROOM",), handles=("T", "n"), container_layers=("ROOMS",)
    )
    found = check([nested], {"type": "layer", "name_pattern": "LUM", "layers": ["LIGHT"]})
    assert found[0]["fix"] == "change the symbol's layer"


# --- duplicates ------------------------------------------------------------------------


def test_a_second_symbol_at_the_same_position_is_a_duplicate() -> None:
    found = check([placed("LUM", 10, 10, "A"), placed("LUM", 10, 10, "B")], {"type": "duplicates", "name_pattern": "*"})
    assert len(found) == 1
    assert found[0]["handle"] == "B" and found[0]["duplicate_of"] == "A" and found[0]["type"] == "duplicates"


def test_every_member_of_a_pile_but_the_first_is_reported() -> None:
    pile = [placed("LUM", 10, 10, handle) for handle in "ABC"]
    found = check(pile, {"type": "duplicates", "name_pattern": "*"})
    assert [violation["handle"] for violation in found] == ["B", "C"]
    assert {violation["duplicate_of"] for violation in found} == {"A"}


def test_tolerance_decides_what_counts_as_the_same_position() -> None:
    placements = [
        placed("LUM", 0, 0, "A"),
        placed("LUM", 0.9, 0, "B"),
        placed("LUM", 50, 0, "C"),
        placed("LUM", 51.1, 0, "D"),
        placed("LUM", 100, 0, "E"),
        placed("LUM", 101, 0, "F"),  # exactly the tolerance away
    ]
    found = check(placements, {"type": "duplicates", "name_pattern": "*", "tolerance": 1.0})
    assert [violation["handle"] for violation in found] == ["B", "F"]


def test_neighbours_across_a_search_cell_border_are_still_found() -> None:
    placements = [placed("LUM", 0.99, 0.99, "A"), placed("LUM", 1.01, 1.01, "B"), placed("LUM", -0.01, 0.0, "C"), placed("LUM", 0.01, 0.0, "D")]
    found = check(placements, {"type": "duplicates", "name_pattern": "*", "tolerance": 1.0})
    assert [violation["handle"] for violation in found] == ["B", "D"]


def test_zero_tolerance_means_exactly_the_same_position() -> None:
    placements = [placed("LUM", 5, 5, "A"), placed("LUM", 5, 5, "B"), placed("LUM", 5.0001, 5, "C")]
    found = check(placements, {"type": "duplicates", "name_pattern": "*", "tolerance": 0})
    assert [violation["handle"] for violation in found] == ["B"]


def test_different_blocks_or_layouts_at_one_position_are_not_duplicates() -> None:
    placements = [
        placed("LUM-A", 0, 0, "A"),
        placed("LUM-B", 0, 0, "B"),
        placed("LUM-A", 0, 0, "C", layout="Layout1"),
        placed("lum-a", 0, 0, "D"),  # the same block, written in another letter case
    ]
    found = check(placements, {"type": "duplicates", "name_pattern": "*"})
    assert [violation["handle"] for violation in found] == ["D"]


# --- scale -----------------------------------------------------------------------------


def test_resized_and_stretched_symbols_are_reported() -> None:
    placements = [
        placed("LUM", 0, 0, "A"),
        placed("LUM", 1, 0, "B", scale=2.0),
        placed("LUM", 2, 0, "C", scale=None),
        placed("LUM", 3, 0, "D", scale=1.0000001),
        placed("LUM", 4, 0, "E", mirrored=True),
    ]
    found = check(placements, {"type": "scale", "name_pattern": "LUM"})
    assert [violation["handle"] for violation in found] == ["B", "C"]
    assert "2" in found[0]["detail"] and "stretched" in found[1]["detail"]


def test_mirrored_symbols_are_reported_only_when_the_rule_says_so() -> None:
    placements = [placed("LUM", 0, 0, "A", mirrored=True)]
    found = check(placements, {"type": "scale", "name_pattern": "LUM", "allow_mirrored": False})
    assert [violation["handle"] for violation in found] == ["A"]
    assert "mirrored" in found[0]["detail"]


# --- hidden ----------------------------------------------------------------------------


def test_symbols_on_layers_that_are_off_or_frozen_are_reported() -> None:
    placements = [
        placed("LUM", 0, 0, "A"),
        placed("LUM", 1, 0, "B", layer="OFF", effective_layer="OFF"),
        placed("LUM", 2, 0, "C", layer="Frozen", effective_layer="Frozen"),
        placed("LUM", 3, 0, "D", layer="NOT-IN-THE-TABLE", effective_layer="NOT-IN-THE-TABLE"),
    ]
    found = check(placements, {"type": "hidden", "name_pattern": "*"})
    assert [violation["handle"] for violation in found] == ["B", "C"]
    assert "off" in found[0]["detail"] and "frozen" in found[1]["detail"]


def test_a_frozen_container_hides_what_is_inside_but_one_that_is_only_off_does_not() -> None:
    inside_frozen = placed("LUM", 0, 0, "n", containers=("ROOM",), handles=("T", "n"), container_layers=("FROZEN",))
    inside_off = placed("LUM", 5, 0, "m", containers=("ROOM",), handles=("U", "m"), container_layers=("OFF",))
    found = check([inside_frozen, inside_off], {"type": "hidden", "name_pattern": "*"})
    assert [violation["path"] for violation in found] == ["T/n"]
    assert "FROZEN" in found[0]["detail"]


# --- the rules themselves --------------------------------------------------------------


def test_violations_carry_the_number_of_their_rule_in_the_order_given() -> None:
    placements = [placed("LUM", 0, 0, "A", layer="WALLS", effective_layer="WALLS", scale=3.0)]
    found = check(
        placements,
        {"type": "scale", "name_pattern": "LUM"},
        {"type": "layer", "name_pattern": "LUM", "layers": ["LIGHT"]},
    )
    assert [(violation["rule"], violation["type"]) for violation in found] == [(1, "scale"), (2, "layer")]


def test_rules_get_their_defaults() -> None:
    rules = normalize_rules([{"type": "Duplicates"}, {"type": "scale"}, {"type": "layer", "layers": "LIGHT"}])
    assert rules[0] == {"type": "duplicates", "name_pattern": "*", "tolerance": 1.0}
    assert rules[1] == {"type": "scale", "name_pattern": "*", "allow_mirrored": True}
    assert rules[2] == {"type": "layer", "name_pattern": "*", "layers": ["LIGHT"]}


@pytest.mark.parametrize(
    "rule, message",
    [
        ({"type": "colour"}, "rule 1"),
        ({"name_pattern": "LUM"}, "type"),
        ({"type": "layer", "name_pattern": "LUM"}, "layers"),
        ({"type": "layer", "layers": []}, "layers"),
        ({"type": "duplicates", "tolerance": -1}, "tolerance"),
        ({"type": "duplicates", "tolerance": "close"}, "tolerance"),
        ({"type": "scale", "unknown_option": 1}, "unknown_option"),
        ("layer", "rule 1"),
    ],
)
def test_a_rule_that_makes_no_sense_is_refused_with_its_number(rule, message) -> None:
    with pytest.raises(ValueError, match=message):
        normalize_rules([rule])


def test_at_least_one_rule_is_needed() -> None:
    with pytest.raises(ValueError):
        normalize_rules([])
