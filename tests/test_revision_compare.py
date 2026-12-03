"""compare_placements: what changed between two revisions, as plain arithmetic."""

from __future__ import annotations

import math
import random

import pytest

from zwcad_standard_mcp.placements import Placement
from zwcad_standard_mcp.revision_compare import compare_placements


def placed(
    name: str,
    x: float,
    y: float,
    handles: tuple[str, ...] = ("H1",),
    containers: tuple[str, ...] = (),
    layer: str = "LIGHT",
    rotation: float = 0.0,
    z: float = 0.0,
    scale: float | None = 1.0,
    mirrored: bool = False,
    layout: str = "Model",
) -> Placement:
    return Placement(
        block_name=name,
        position=(float(x), float(y), float(z)),
        rotation=rotation,
        mirrored=mirrored,
        scale=scale,
        layer=layer,
        effective_layer=layer,
        containers=containers,
        handles=handles,
        layout=layout,
        in_xref=False,
    )


def numbers(result: dict, block: str) -> tuple[int, ...]:
    row = result["summary"][block]
    return tuple(row[key] for key in ("before", "after", "unchanged", "added", "removed", "moved", "changed"))


def test_identical_drawings_have_nothing_to_report() -> None:
    drawing = [placed("LUM", 0, 0, ("A",)), placed("LUM", 10, 0, ("B",)), placed("SPOT", 5, 5, ("C",))]
    result = compare_placements(drawing, list(drawing))
    assert numbers(result, "LUM") == (2, 2, 2, 0, 0, 0, 0)
    assert numbers(result, "SPOT") == (1, 1, 1, 0, 0, 0, 0)
    assert result["totals"] == {"before": 3, "after": 3, "unchanged": 3, "added": 0, "removed": 0, "moved": 0, "changed": 0}
    assert all(result[key] == [] for key in ("added", "removed", "moved", "changed", "containers_moved"))


def test_two_empty_drawings() -> None:
    result = compare_placements([], [])
    assert result["summary"] == {} and result["totals"]["before"] == 0 and result["added"] == []


def test_added_and_removed() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 10, 0, ("B",))]
    after = [placed("LUM", 0, 0, ("A",)), placed("LUM", 50, 50, ("Z",), layer="NEW")]
    result = compare_placements(before, after)
    assert numbers(result, "LUM") == (2, 2, 1, 1, 1, 0, 0)
    assert result["added"] == [{"block_name": "LUM", "position": [50.0, 50.0, 0.0], "layer": "NEW", "path": "Z", "containers": []}]
    assert result["removed"] == [{"block_name": "LUM", "position": [10.0, 0.0, 0.0], "layer": "LIGHT", "path": "B", "containers": []}]


def test_the_same_object_somewhere_else_is_moved() -> None:
    result = compare_placements([placed("LUM", 0, 0, ("A",))], [placed("LUM", 30, 40, ("A",))])
    assert numbers(result, "LUM") == (1, 1, 0, 0, 0, 1, 0)
    assert result["moved"] == [
        {
            "block_name": "LUM",
            "from": [0.0, 0.0, 0.0],
            "to": [30.0, 40.0, 0.0],
            "distance": 50.0,
            "path": "A",
            "containers": [],
        }
    ]
    assert result["added"] == [] and result["removed"] == []


def test_without_handles_a_move_is_removed_plus_added() -> None:
    result = compare_placements([placed("LUM", 0, 0, ("A",))], [placed("LUM", 30, 40, ("A",))], use_handles=False)
    assert numbers(result, "LUM") == (1, 1, 0, 1, 1, 0, 0)


def test_a_different_block_with_the_same_handle_is_not_a_move() -> None:
    result = compare_placements([placed("LUM", 0, 0, ("A",))], [placed("SPOT", 30, 40, ("A",))])
    assert numbers(result, "LUM") == (1, 0, 0, 0, 1, 0, 0) and numbers(result, "SPOT") == (0, 1, 0, 1, 0, 0, 0)


def test_tolerance_includes_its_edge() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 100, 0, ("B",))]
    after = [placed("LUM", 1.0, 0, ("X",)), placed("LUM", 101.5, 0, ("Y",))]
    result = compare_placements(before, after, tolerance=1.0)
    assert numbers(result, "LUM") == (2, 2, 1, 1, 1, 0, 0)
    assert result["removed"][0]["path"] == "B" and result["added"][0]["path"] == "Y"


def test_zero_tolerance_means_the_very_same_point() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 5, 5, ("B",))]
    after = [placed("LUM", 0, 0, ("X",)), placed("LUM", 5, 5.0001, ("Y",))]
    assert numbers(compare_placements(before, after, tolerance=0.0), "LUM") == (2, 2, 1, 1, 1, 0, 0)


def test_the_nearest_partner_wins() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 0.8, 0, ("B",))]
    after = [placed("LUM", 0.9, 0, ("X",))]
    result = compare_placements(before, after, tolerance=1.0)
    assert numbers(result, "LUM") == (2, 1, 1, 0, 1, 0, 0)
    assert result["removed"][0]["path"] == "A"


def test_a_shifted_revision_is_compared_through_the_offset() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 10, 0, ("B",))]
    after = [placed("LUM", 1000, 500, ("A",)), placed("LUM", 1010, 500, ("B",)), placed("LUM", 1020, 500, ("C",))]
    shifted = compare_placements(before, after, offset=(1000.0, 500.0))
    assert numbers(shifted, "LUM") == (2, 3, 2, 1, 0, 0, 0)
    assert shifted["added"][0]["position"] == [1020.0, 500.0, 0.0]  # in the newer drawing's own coordinates
    plain = compare_placements(before, after)
    assert numbers(plain, "LUM") == (2, 3, 0, 1, 0, 2, 0)


def test_symbols_on_one_spot_are_matched_one_to_one() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 0, 0, ("B",))]
    after = [placed("LUM", 0, 0, ("B",)), placed("LUM", 0, 0, ("C",)), placed("LUM", 0, 0, ("A",))]
    result = compare_placements(before, after)
    assert numbers(result, "LUM") == (2, 3, 2, 1, 0, 0, 0)
    assert [item["path"] for item in result["added"]] == ["C"]


def test_position_is_matched_before_handles() -> None:
    # A stays where a symbol was, although its own object went elsewhere: one unchanged spot, one new spot.
    before = [placed("LUM", 0, 0, ("A",))]
    after = [placed("LUM", 50, 0, ("A",)), placed("LUM", 0, 0, ("N",))]
    result = compare_placements(before, after)
    assert numbers(result, "LUM") == (1, 2, 1, 1, 0, 0, 0)
    assert result["added"][0]["position"] == [50.0, 0.0, 0.0]


def test_a_changed_layer_or_rotation_at_the_same_spot() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 10, 0, ("B",)), placed("LUM", 20, 0, ("C",))]
    after = [
        placed("LUM", 0, 0, ("A",), layer="EMERGENCY"),
        placed("LUM", 10, 0, ("B",), rotation=math.pi / 2),
        placed("LUM", 20, 0, ("C",)),
    ]
    result = compare_placements(before, after)
    assert numbers(result, "LUM") == (3, 3, 1, 0, 0, 0, 2)
    by_path = {item["path"]: item for item in result["changed"]}
    assert by_path["A"]["differences"] == [{"what": "layer", "before": "LIGHT", "after": "EMERGENCY"}]
    assert by_path["B"]["differences"] == [{"what": "rotation", "before": 0.0, "after": 90.0}]
    assert by_path["A"]["position"] == [0.0, 0.0, 0.0]


def test_a_full_turn_or_letter_case_is_no_change() -> None:
    before = [placed("LUM", 0, 0, ("A",), layer="Light", rotation=0.0)]
    after = [placed("lum", 0, 0, ("A",), layer="LIGHT", rotation=2 * math.pi)]
    result = compare_placements(before, after)
    assert result["totals"]["unchanged"] == 1 and result["changed"] == []
    assert list(result["summary"]) == ["LUM"]


def test_size_mirror_and_height_changes_are_reported() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 10, 0, ("B",)), placed("LUM", 20, 0, ("C",))]
    after = [
        placed("LUM", 0, 0, ("A",), scale=2.0),
        placed("LUM", 10, 0, ("B",), mirrored=True),
        placed("LUM", 20, 0, ("C",), z=2700.0),
    ]
    result = compare_placements(before, after)
    kinds = {item["path"]: [difference["what"] for difference in item["differences"]] for item in result["changed"]}
    assert kinds == {"A": ["scale"], "B": ["mirrored"], "C": ["elevation"]}


def test_a_moved_symbol_also_says_what_else_changed() -> None:
    result = compare_placements([placed("LUM", 0, 0, ("A",))], [placed("LUM", 30, 40, ("A",), layer="NEW")])
    assert result["moved"][0]["differences"] == [{"what": "layer", "before": "LIGHT", "after": "NEW"}]


def test_symbols_in_different_layouts_are_not_partners() -> None:
    result = compare_placements([placed("LUM", 0, 0, ("A",))], [placed("LUM", 0, 0, ("X",), layout="Sheet 1")])
    assert numbers(result, "LUM") == (1, 1, 0, 1, 1, 0, 0)


def room(top: str, x: float, y: float) -> list[Placement]:
    return [placed("LUM", x + dx, y + 1, (top, child), ("ROOM",)) for child, dx in (("a", 1), ("b", 3), ("c", 5))]


def test_a_moved_container_is_summarised_once() -> None:
    before = room("R1", 0, 0) + room("R2", 100, 0)
    after = room("R1", 500, 20) + room("R2", 100, 0)
    result = compare_placements(before, after)
    assert numbers(result, "LUM") == (6, 6, 3, 0, 0, 3, 0)
    assert result["containers_moved"] == [
        {"container": "ROOM", "handle": "R1", "vector": [500.0, 20.0], "distance": math.hypot(500, 20), "symbols": 3, "by_block": {"LUM": 3}}
    ]
    assert result["added"] == [] and result["removed"] == []


def test_symbols_moved_by_different_amounts_are_not_a_moved_container() -> None:
    before = room("R1", 0, 0)
    after = [placed("LUM", 501, 1, ("R1", "a"), ("ROOM",)), placed("LUM", 503, 1, ("R1", "b"), ("ROOM",)), placed("LUM", 5, 400, ("R1", "c"), ("ROOM",))]
    result = compare_placements(before, after)
    assert result["totals"]["moved"] == 3 and result["containers_moved"] == []


def test_a_container_with_a_symbol_left_in_place_did_not_move() -> None:
    before = room("R1", 0, 0)
    after = [placed("LUM", 1, 1, ("R1", "a"), ("ROOM",)), placed("LUM", 503, 1, ("R1", "b"), ("ROOM",)), placed("LUM", 505, 1, ("R1", "c"), ("ROOM",))]
    result = compare_placements(before, after)
    assert result["totals"]["moved"] == 2 and result["containers_moved"] == []


def test_known_container_positions_decide_whether_the_container_moved() -> None:
    before = [placed("LUM", 1, 1, ("R1", "a"), ("ROOM",))]
    after = [placed("LUM", 501, 1, ("R1", "a"), ("ROOM",))]
    stayed = compare_placements(before, after, top_before={"R1": (0.0, 0.0, 0.0)}, top_after={"R1": (0.0, 0.0, 0.0)})
    assert stayed["totals"]["moved"] == 1 and stayed["containers_moved"] == []
    moved = compare_placements(before, after, top_before={"R1": (0.0, 0.0, 0.0)}, top_after={"R1": (500.0, 0.0, 0.0)})
    assert [item["handle"] for item in moved["containers_moved"]] == ["R1"]


def test_shared_handles_are_counted() -> None:
    before = [placed("LUM", 0, 0, ("A",)), placed("LUM", 10, 0, ("B",))]
    after = [placed("LUM", 0, 0, ("A",)), placed("LUM", 10, 0, ("Q",))]
    assert compare_placements(before, after)["shared_handles"] == 1


@pytest.mark.parametrize("tolerance", [-1.0, float("nan"), float("inf")])
def test_a_senseless_tolerance_is_refused(tolerance: float) -> None:
    with pytest.raises(ValueError):
        compare_placements([], [], tolerance=tolerance)


@pytest.mark.parametrize("seed", range(6))
def test_every_symbol_is_accounted_for_exactly_once(seed: int) -> None:
    rng = random.Random(seed)
    names = ["LUM", "SPOT", "EXIT"]
    before = [
        placed(rng.choice(names), rng.randrange(0, 40) * 5, rng.randrange(0, 40) * 5, (f"H{index}",), layer=rng.choice(["A", "B"]))
        for index in range(300)
    ]
    after = []
    for item in before:
        roll = rng.random()
        if roll < 0.15:
            continue  # removed
        x, y, _z = item.position
        if roll < 0.35:
            x, y = x + rng.choice([-50, 5, 300]), y + rng.choice([0, 5])
        layer = "C" if roll > 0.9 else item.layer
        after.append(placed(item.block_name, x, y, item.handles, layer=layer))
    after += [placed(rng.choice(names), rng.randrange(0, 40) * 5, rng.randrange(0, 40) * 5, (f"N{index}",)) for index in range(40)]
    result = compare_placements(before, after)
    for block, row in result["summary"].items():
        assert row["unchanged"] + row["moved"] + row["changed"] + row["removed"] == row["before"], block
        assert row["unchanged"] + row["moved"] + row["changed"] + row["added"] == row["after"], block
        assert row["before"] == sum(1 for item in before if item.block_name == block)
        assert row["after"] == sum(1 for item in after if item.block_name == block)
    for key in ("added", "removed", "moved", "changed"):
        assert len(result[key]) == result["totals"][key]
    assert len({item["path"] for item in result["added"]}) == len(result["added"])


def test_handles_are_used_when_the_same_spots_carry_the_same_objects() -> None:
    before = [placed("LUM", 10 * n, 0, (f"H{n}",)) for n in range(10)] + [placed("LUM", 500, 0, ("M",))]
    after = [placed("LUM", 10 * n, 0, (f"H{n}",)) for n in range(10)] + [placed("LUM", 900, 0, ("M",))]
    result = compare_placements(before, after)
    assert result["handles_used"] is True
    assert numbers(result, "LUM") == (11, 11, 10, 0, 0, 1, 0)


def test_handles_are_not_trusted_when_the_same_spots_carry_other_objects() -> None:
    # The newer file was exported again: every object got a new handle, and by chance one new
    # symbol carries the handle of a symbol that is gone. That is not a move.
    before = [placed("LUM", 10 * n, 0, (f"A{n}",)) for n in range(10)] + [placed("LUM", 500, 0, ("X",))]
    after = [placed("LUM", 10 * n, 0, (f"B{n}",)) for n in range(10)] + [placed("LUM", 900, 0, ("X",))]
    result = compare_placements(before, after)
    assert result["handles_used"] is False
    assert numbers(result, "LUM") == (11, 11, 10, 1, 1, 0, 0)
    assert result["moved"] == [] and result["containers_moved"] == []


def test_handles_partly_reused_by_an_export_are_not_trusted() -> None:
    # Half of the unchanged spots kept their handle, half did not: not an edited copy.
    before = [placed("LUM", 10 * n, 0, (f"A{n}",)) for n in range(10)] + [placed("LUM", 500, 0, ("X",))]
    after = [placed("LUM", 10 * n, 0, (f"A{n}" if n < 5 else f"B{n}",)) for n in range(10)] + [placed("LUM", 900, 0, ("X",))]
    result = compare_placements(before, after)
    assert result["handles_used"] is False and result["totals"]["moved"] == 0


def test_with_no_spot_in_common_the_block_names_behind_shared_handles_decide() -> None:
    # Everything moved. In an edited copy the same handle is still the same block ...
    before = [placed("LUM", 0, 0, ("A",)), placed("SPOT", 10, 0, ("B",)), placed("EXIT", 20, 0, ("C",))]
    moved = [placed("LUM", 0, 500, ("A",)), placed("SPOT", 10, 500, ("B",)), placed("EXIT", 20, 500, ("C",))]
    assert compare_placements(before, moved)["totals"]["moved"] == 3
    # ... in an unrelated file it is some other block.
    other = [placed("SPOT", 0, 500, ("A",)), placed("EXIT", 10, 500, ("B",)), placed("LUM", 20, 500, ("C",))]
    result = compare_placements(before, other)
    assert result["handles_used"] is False and result["totals"]["moved"] == 0


def test_handles_switched_off_are_reported_as_not_used() -> None:
    drawing = [placed("LUM", 0, 0, ("A",))]
    assert compare_placements(drawing, list(drawing), use_handles=False)["handles_used"] is False
