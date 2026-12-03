"""Assigning points and labels to outlines such as rooms or zones. No ZWCAD needed."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import math

from zwcad_standard_mcp.geometry import chords_cross, point_in_outline, point_position


@dataclass(frozen=True)
class Outline:
    """A closed polyline: corner points, arc bulges, and the area and length ZWCAD reports."""

    handle: str
    vertices: tuple[tuple[float, float], ...]
    bulges: tuple[float, ...]
    area: float
    length: float
    layer: str


def _smallest_first(outlines: Sequence[Outline]) -> list[Outline]:
    # The handle breaks ties, so the result does not depend on the order given.
    return sorted(outlines, key=lambda outline: (outline.area, outline.handle))


def assign_to_outlines(points: Sequence[Sequence[float]], outlines: Sequence[Outline]) -> list[str | None]:
    """For each point, the handle of the smallest outline that contains it, or None."""
    ordered = _smallest_first(outlines)
    assigned: list[str | None] = []
    for point in points:
        handle = None
        for outline in ordered:
            if point_in_outline(point, outline.vertices, outline.bulges):
                handle = outline.handle
                break
        assigned.append(handle)
    return assigned


def name_outlines(
    outlines: Sequence[Outline], labels: Sequence[tuple[str, Sequence[float]]]
) -> dict[str, dict]:
    """Name each outline by the label inside it.

    Each label belongs to the smallest outline around it. An outline gets a
    name only when exactly one label belongs to it; otherwise the candidates
    are listed and nothing is chosen.
    """
    names: dict[str, dict] = {outline.handle: {"label": None, "candidates": []} for outline in outlines}
    owners = assign_to_outlines([position for _text, position in labels], outlines)
    for (text, _position), owner in zip(labels, owners):
        if owner is not None:
            names[owner]["candidates"].append(text)
    for entry in names.values():
        if len(entry["candidates"]) == 1:
            entry["label"] = entry["candidates"][0]
    return names


def _box(outline: Outline) -> tuple[float, float, float, float]:
    xs = [x for x, _y in outline.vertices]
    ys = [y for _x, y in outline.vertices]
    return min(xs), min(ys), max(xs), max(ys)


def outline_relations(outlines: Sequence[Outline]) -> dict[str, dict]:
    """How the outlines lie against each other, so that no floor is counted twice unnoticed.

    For every outline handle: ``inside`` is the smallest larger outline that
    holds all its corners, ``duplicate_of`` the first outline (smallest first,
    then by handle: the one that also receives the points) drawn over the very
    same area, and ``overlaps`` the outlines it partly overlaps. Rooms that
    only share a wall do not overlap. Arc sides are judged by their corners
    and straight chords.
    """
    ordered = _smallest_first(outlines)
    boxes = {outline.handle: _box(outline) for outline in ordered}
    relations: dict[str, dict] = {
        outline.handle: {"inside": None, "duplicate_of": None, "overlaps": []} for outline in ordered
    }

    def holds(outer: Outline, inner: Outline) -> bool:
        return all(point_in_outline(vertex, outer.vertices, outer.bulges) for vertex in inner.vertices)

    def pokes_into(outer: Outline, inner: Outline) -> bool:
        return any(point_position(vertex, outer.vertices, outer.bulges) == "inside" for vertex in inner.vertices)

    for position, small in enumerate(ordered):
        for large in ordered[position + 1 :]:
            a, b = boxes[small.handle], boxes[large.handle]
            if a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1]:
                continue
            small_in_large = holds(large, small)
            same_size = math.isclose(small.area, large.area, rel_tol=1e-9, abs_tol=1e-12)
            if small_in_large and same_size and holds(small, large):
                if relations[large.handle]["duplicate_of"] is None:
                    relations[large.handle]["duplicate_of"] = relations[small.handle]["duplicate_of"] or small.handle
            elif small_in_large and not same_size:
                # ``ordered`` runs from small to large, so the first holder found is the smallest.
                pass
            elif chords_cross(small.vertices, large.vertices) or pokes_into(large, small) or pokes_into(small, large):
                relations[small.handle]["overlaps"].append(large.handle)
                relations[large.handle]["overlaps"].append(small.handle)
    for position, small in enumerate(ordered):
        for large in ordered[position + 1 :]:
            if math.isclose(small.area, large.area, rel_tol=1e-9, abs_tol=1e-12):
                continue
            if holds(large, small):
                relations[small.handle]["inside"] = large.handle
                break
    for entry in relations.values():
        entry["overlaps"].sort()
    return relations
