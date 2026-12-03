"""Transforms and outline geometry used to locate blocks and assign them to areas."""

from __future__ import annotations

import math

import pytest

from zwcad_standard_mcp.geometry import Affine, point_position


def close(point: tuple[float, ...], expected: tuple[float, ...]) -> bool:
    return point == pytest.approx(expected, abs=1e-9)


def test_identity_keeps_a_point() -> None:
    assert close(Affine.identity().apply((3.0, -2.0, 1.0)), (3.0, -2.0, 1.0))


def test_insert_moves_to_the_insertion_point() -> None:
    assert close(Affine.insert((10.0, 20.0, 0.0)).apply((1.0, 2.0, 0.0)), (11.0, 22.0, 0.0))


def test_insert_rotates_about_z() -> None:
    quarter = Affine.insert((0.0, 0.0, 0.0), rotation=math.pi / 2)
    assert close(quarter.apply((1.0, 0.0, 0.0)), (0.0, 1.0, 0.0))


def test_insert_scales_each_axis() -> None:
    scaled = Affine.insert((0.0, 0.0, 0.0), scale=(2.0, 3.0, 1.0))
    assert close(scaled.apply((1.0, 1.0, 0.0)), (2.0, 3.0, 0.0))


def test_insert_subtracts_the_block_base_point_first() -> None:
    placed = Affine.insert((100.0, 0.0, 0.0), rotation=math.pi / 2, base=(1.0, 1.0, 0.0))
    # (2, 1) is one unit right of the base point; after a quarter turn it is one unit up.
    assert close(placed.apply((2.0, 1.0, 0.0)), (100.0, 1.0, 0.0))


def test_then_applies_the_inner_transform_first() -> None:
    outer = Affine.insert((10.0, 0.0, 0.0))
    inner = Affine.insert((1.0, 2.0, 0.0))
    assert close(outer.then(inner).apply((0.0, 0.0, 0.0)), (11.0, 2.0, 0.0))


def test_child_of_a_rotated_container() -> None:
    container = Affine.insert((100.0, 0.0, 0.0), rotation=math.pi / 2)
    assert close(container.apply((10.0, 0.0, 0.0)), (100.0, 10.0, 0.0))


def test_scale_applies_before_rotation() -> None:
    placed = Affine.insert((0.0, 0.0, 0.0), scale=(2.0, 1.0, 1.0), rotation=math.pi / 2)
    assert close(placed.apply((1.0, 0.0, 0.0)), (0.0, 2.0, 0.0))


def test_negative_x_scale_is_mirrored() -> None:
    assert Affine.insert((0.0, 0.0, 0.0), scale=(-1.0, 1.0, 1.0)).mirrored is True
    assert Affine.insert((0.0, 0.0, 0.0), rotation=1.0).mirrored is False


def test_two_mirrors_are_not_mirrored() -> None:
    mirror = Affine.insert((0.0, 0.0, 0.0), scale=(-1.0, 1.0, 1.0))
    assert mirror.then(mirror).mirrored is False


def test_flipped_normal_flips_the_x_axis() -> None:
    flipped = Affine.insert((5.0, 5.0, 0.0), normal=(0.0, 0.0, -1.0))
    assert close(flipped.apply((1.0, 0.0, 0.0)), (4.0, 5.0, 0.0))
    assert close(flipped.apply((0.0, 1.0, 0.0)), (5.0, 6.0, 0.0))
    assert flipped.mirrored is True


def test_x_axis_angle_is_the_plan_rotation() -> None:
    assert Affine.insert((0.0, 0.0, 0.0), rotation=math.pi / 2).x_axis_angle == pytest.approx(math.pi / 2)
    nested = Affine.insert((0.0, 0.0, 0.0), rotation=math.pi).then(
        Affine.insert((0.0, 0.0, 0.0), rotation=math.pi * 1.5)
    )
    assert nested.x_axis_angle == pytest.approx(math.pi / 2)
    assert 0.0 <= Affine.insert((0.0, 0.0, 0.0), rotation=-0.25).x_axis_angle < 2 * math.pi


def test_uniform_scale() -> None:
    assert Affine.insert((0.0, 0.0, 0.0), scale=(2.0, 2.0, 1.0)).uniform_scale == pytest.approx(2.0)
    assert Affine.insert((0.0, 0.0, 0.0), scale=(-2.0, 2.0, 1.0)).uniform_scale == pytest.approx(2.0)
    assert Affine.insert((0.0, 0.0, 0.0), scale=(2.0, 3.0, 1.0)).uniform_scale is None
    doubled_twice = Affine.insert((0.0, 0.0, 0.0), scale=(2.0, 2.0, 2.0)).then(
        Affine.insert((7.0, 0.0, 0.0), scale=(2.0, 2.0, 2.0), rotation=0.3)
    )
    assert doubled_twice.uniform_scale == pytest.approx(4.0)


# --- outlines ------------------------------------------------------------------

from zwcad_standard_mcp.geometry import outline_area, outline_length, point_in_outline  # noqa: E402

SQUARE = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
L_SHAPE = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0), (1.0, 2.0), (0.0, 2.0)]
# The bottom side of the square replaced by a half circle that bulges outward (downward).
BULGED_OUT = [1.0, 0.0, 0.0, 0.0]
# The same side bulging inward (upward), a quarter of the way to a half circle.
BULGED_IN = [-math.tan(math.pi / 8), 0.0, 0.0, 0.0]


def test_point_inside_and_outside_a_square() -> None:
    assert point_in_outline((0.5, 0.5, 0.0), SQUARE) is True
    assert point_in_outline((1.5, 0.5, 0.0), SQUARE) is False
    assert point_in_outline((0.5, -0.1, 0.0), SQUARE) is False


def test_point_on_the_edge_or_a_corner_counts_as_inside() -> None:
    assert point_in_outline((0.0, 0.5, 0.0), SQUARE) is True
    assert point_in_outline((1.0, 1.0, 0.0), SQUARE) is True
    assert point_in_outline((0.5, 1.0, 0.0), SQUARE) is True


def test_direction_of_drawing_does_not_matter() -> None:
    clockwise = list(reversed(SQUARE))
    assert point_in_outline((0.5, 0.5, 0.0), clockwise) is True
    assert point_in_outline((1.5, 0.5, 0.0), clockwise) is False


def test_concave_outline() -> None:
    assert point_in_outline((0.5, 1.5, 0.0), L_SHAPE) is True
    assert point_in_outline((1.5, 0.5, 0.0), L_SHAPE) is True
    assert point_in_outline((1.5, 1.5, 0.0), L_SHAPE) is False


def test_arc_that_bulges_outward_adds_its_area() -> None:
    assert point_in_outline((0.5, -0.4, 0.0), SQUARE, BULGED_OUT) is True
    assert point_in_outline((0.5, -0.6, 0.0), SQUARE, BULGED_OUT) is False
    assert point_in_outline((0.05, -0.4, 0.0), SQUARE, BULGED_OUT) is False  # beside the half circle
    assert point_in_outline((0.5, -0.5, 0.0), SQUARE, BULGED_OUT) is True  # on the arc itself


def test_arc_that_bulges_inward_removes_its_area() -> None:
    sagitta = 0.5 * math.tan(math.pi / 8)
    assert point_in_outline((0.5, sagitta / 2, 0.0), SQUARE, BULGED_IN) is False
    assert point_in_outline((0.5, sagitta * 1.5, 0.0), SQUARE, BULGED_IN) is True


def test_outline_area() -> None:
    assert outline_area(SQUARE) == pytest.approx(1.0)
    assert outline_area(list(reversed(SQUARE))) == pytest.approx(1.0)
    assert outline_area(L_SHAPE) == pytest.approx(3.0)
    assert outline_area(SQUARE, BULGED_OUT) == pytest.approx(1.0 + math.pi / 8)
    # Quarter-circle arc on a unit chord: radius sqrt(1/2), segment area r*r/2*(theta - sin theta).
    segment = 0.5 / 2 * (math.pi / 2 - 1.0)
    assert outline_area(SQUARE, BULGED_IN) == pytest.approx(1.0 - segment)


def test_outline_length() -> None:
    assert outline_length(SQUARE) == pytest.approx(4.0)
    assert outline_length(SQUARE, closed=False) == pytest.approx(3.0)
    assert outline_length(SQUARE, BULGED_OUT) == pytest.approx(3.0 + math.pi / 2)


def test_degenerate_outlines_contain_nothing() -> None:
    assert point_in_outline((0.0, 0.0, 0.0), []) is False
    assert point_in_outline((0.5, 0.0, 0.0), [(0.0, 0.0), (1.0, 0.0)]) is False
    assert outline_area([(0.0, 0.0), (1.0, 0.0)]) == 0.0


def test_uniform_scale_is_none_when_a_stretch_is_hidden_by_a_turn() -> None:
    # A container stretched 2 x 1 that holds a block turned 45 degrees: both axes of the
    # result are equally long, but they are no longer at right angles, so lengths are distorted.
    stretched = Affine.insert((0.0, 0.0, 0.0), scale=(2.0, 1.0, 1.0))
    turned = Affine.insert((0.0, 0.0, 0.0), rotation=math.pi / 4)
    assert stretched.then(turned).uniform_scale is None


def test_uniform_scale_survives_turns_and_mirroring() -> None:
    outer = Affine.insert((5.0, 5.0, 0.0), scale=(-3.0, 3.0, 3.0), rotation=1.0)
    inner = Affine.insert((1.0, 2.0, 0.0), rotation=0.7)
    assert outer.then(inner).uniform_scale == pytest.approx(3.0)


TEN = ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))


@pytest.mark.parametrize(
    ("point", "expected"),
    [((5.0, 5.0), "inside"), ((10.0, 5.0), "edge"), ((0.0, 0.0), "edge"), ((10.5, 5.0), "outside"), ((5.0, -1.0), "outside")],
)
def test_point_position_tells_the_edge_from_the_inside(point: tuple[float, float], expected: str) -> None:
    assert point_position(point, TEN) == expected


def test_point_position_on_an_arc_side() -> None:
    # The right side bulges outwards as a half circle of radius 5 around (10, 5).
    bulges = (0.0, 1.0, 0.0, 0.0)
    assert point_position((15.0, 5.0), TEN, bulges) == "edge"
    assert point_position((14.0, 5.0), TEN, bulges) == "inside"
    assert point_position((16.0, 5.0), TEN, bulges) == "outside"
