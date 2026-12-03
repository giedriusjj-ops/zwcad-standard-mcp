"""Assigning points and labels to outlines (rooms, zones)."""

from __future__ import annotations

from zwcad_standard_mcp.areas import Outline, assign_to_outlines, name_outlines, outline_relations


def box(handle: str, x0: float, y0: float, x1: float, y1: float) -> Outline:
    vertices = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    return Outline(
        handle=handle,
        vertices=vertices,
        bulges=(0.0, 0.0, 0.0, 0.0),
        area=(x1 - x0) * (y1 - y0),
        length=2 * (x1 - x0) + 2 * (y1 - y0),
        layer="ROOMS",
    )


ROOM_A = box("A", 0, 0, 10, 10)
ROOM_B = box("B", 20, 0, 30, 10)
CLOSET = box("C", 1, 1, 3, 3)  # inside room A


def test_each_point_goes_to_the_outline_that_contains_it() -> None:
    points = [(5.0, 5.0, 0.0), (25.0, 5.0, 0.0), (15.0, 5.0, 0.0)]
    assert assign_to_outlines(points, [ROOM_A, ROOM_B]) == ["A", "B", None]


def test_a_point_in_nested_outlines_goes_to_the_smallest() -> None:
    assert assign_to_outlines([(2.0, 2.0, 0.0), (5.0, 5.0, 0.0)], [ROOM_A, CLOSET]) == ["C", "A"]
    assert assign_to_outlines([(2.0, 2.0, 0.0)], [CLOSET, ROOM_A]) == ["C"]


def test_a_point_on_a_shared_edge_is_counted_once() -> None:
    left, right = box("L", 0, 0, 10, 10), box("R", 10, 0, 20, 10)
    assigned = assign_to_outlines([(10.0, 5.0, 0.0)], [left, right])
    assert assigned in (["L"], ["R"])
    assert assign_to_outlines([(10.0, 5.0, 0.0)], [right, left]) == assigned  # the order given does not matter


def test_no_outlines_means_nothing_is_assigned() -> None:
    assert assign_to_outlines([(1.0, 1.0, 0.0)], []) == [None]
    assert assign_to_outlines([], [ROOM_A]) == []


def test_an_outline_is_named_by_the_single_label_inside_it() -> None:
    names = name_outlines([ROOM_A, ROOM_B], [("101", (5.0, 5.0, 0.0)), ("102", (25.0, 5.0, 0.0))])
    assert names["A"] == {"label": "101", "candidates": ["101"]}
    assert names["B"] == {"label": "102", "candidates": ["102"]}


def test_two_labels_in_one_outline_are_offered_not_chosen() -> None:
    names = name_outlines([ROOM_A], [("101", (5.0, 5.0, 0.0)), ("KING BED", (6.0, 6.0, 0.0))])
    assert names["A"] == {"label": None, "candidates": ["101", "KING BED"]}


def test_an_outline_without_a_label_has_none() -> None:
    names = name_outlines([ROOM_A, ROOM_B], [("101", (5.0, 5.0, 0.0))])
    assert names["B"] == {"label": None, "candidates": []}


def test_a_label_belongs_to_the_smallest_outline_around_it() -> None:
    names = name_outlines([ROOM_A, CLOSET], [("101", (5.0, 5.0, 0.0)), ("WC", (2.0, 2.0, 0.0))])
    assert names["A"]["label"] == "101"
    assert names["C"]["label"] == "WC"


def test_labels_outside_every_outline_are_ignored() -> None:
    names = name_outlines([ROOM_A], [("lost", (50.0, 50.0, 0.0))])
    assert names["A"] == {"label": None, "candidates": []}


def relations(*outlines: Outline) -> dict[str, tuple]:
    found = outline_relations(list(outlines))
    return {handle: (entry["inside"], entry["duplicate_of"], entry["overlaps"]) for handle, entry in found.items()}


def test_separate_and_nested_outlines() -> None:
    assert relations(ROOM_A, ROOM_B, CLOSET) == {"A": (None, None, []), "B": (None, None, []), "C": ("A", None, [])}


def test_an_outline_inside_two_others_names_the_smaller_one() -> None:
    floor = box("F", -5, -5, 50, 50)
    assert relations(floor, ROOM_A, CLOSET)["C"] == ("A", None, [])
    assert relations(floor, ROOM_A, CLOSET)["A"] == ("F", None, [])


def test_the_same_outline_drawn_twice_is_a_duplicate_of_the_first_by_handle() -> None:
    twin = box("A2", 0, 0, 10, 10)
    assert relations(twin, ROOM_A) == {"A": (None, None, []), "A2": (None, "A", [])}


def test_a_duplicate_started_at_another_corner_is_still_a_duplicate() -> None:
    turned = Outline("Z", ((10.0, 10.0), (0.0, 10.0), (0.0, 0.0), (10.0, 0.0)), (0.0,) * 4, 100.0, 40.0, "ROOMS")
    assert relations(ROOM_A, turned)["Z"] == (None, "A", [])


def test_rooms_that_share_a_wall_do_not_overlap() -> None:
    neighbour = box("N", 10, 0, 20, 10)
    longer = box("L", 10, -5, 20, 15)  # its wall runs past room A's corners
    assert relations(ROOM_A, neighbour, longer)["A"] == (None, None, [])


def test_outlines_that_cross_are_reported_on_both() -> None:
    crossing = box("X", 5, 5, 15, 15)
    assert relations(ROOM_A, crossing, ROOM_B) == {"A": (None, None, ["X"]), "B": (None, None, []), "X": (None, None, ["A"])}


def test_outlines_that_cross_without_a_corner_inside_each_other() -> None:
    upright = box("U", 4, -5, 6, 15)  # a plus sign together with room A
    assert relations(ROOM_A, upright) == {"A": (None, None, ["U"]), "U": (None, None, ["A"])}


def test_points_in_a_duplicated_outline_go_to_the_first_by_handle() -> None:
    twin = box("A2", 0, 0, 10, 10)
    assert assign_to_outlines([(5.0, 5.0, 0.0)], [twin, ROOM_A]) == ["A"]
