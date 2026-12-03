"""Plain geometry: block transforms and outline tests. No ZWCAD needed."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

Point = tuple[float, float, float]
Matrix = tuple[Point, Point, Point]

_IDENTITY: Matrix = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
_ARBITRARY_AXIS_LIMIT = 1.0 / 64.0


def _cross(a: Point, b: Point) -> Point:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(vector: Point) -> Point:
    length = math.sqrt(vector[0] ** 2 + vector[1] ** 2 + vector[2] ** 2)
    if length == 0.0:
        return (0.0, 0.0, 1.0)
    return (vector[0] / length, vector[1] / length, vector[2] / length)


def _multiply(a: Matrix, b: Matrix) -> Matrix:
    return tuple(  # type: ignore[return-value]
        tuple(sum(a[row][k] * b[k][column] for k in range(3)) for column in range(3)) for row in range(3)
    )


def _transform(matrix: Matrix, point: Point) -> Point:
    return (
        matrix[0][0] * point[0] + matrix[0][1] * point[1] + matrix[0][2] * point[2],
        matrix[1][0] * point[0] + matrix[1][1] * point[1] + matrix[1][2] * point[2],
        matrix[2][0] * point[0] + matrix[2][1] * point[1] + matrix[2][2] * point[2],
    )


def _object_axes(normal: Point) -> Matrix:
    """Matrix whose columns are the X, Y and Z axes of an object drawn with ``normal``.

    This is the DXF "arbitrary axis algorithm": the object's own X axis is
    derived from its normal, which is how a mirrored block ends up with a
    normal pointing down and its X axis reversed.
    """
    z_axis = _unit(normal)
    if abs(z_axis[0]) < _ARBITRARY_AXIS_LIMIT and abs(z_axis[1]) < _ARBITRARY_AXIS_LIMIT:
        x_axis = _unit(_cross((0.0, 1.0, 0.0), z_axis))
    else:
        x_axis = _unit(_cross((0.0, 0.0, 1.0), z_axis))
    y_axis = _unit(_cross(z_axis, x_axis))
    return (
        (x_axis[0], y_axis[0], z_axis[0]),
        (x_axis[1], y_axis[1], z_axis[1]),
        (x_axis[2], y_axis[2], z_axis[2]),
    )


@dataclass(frozen=True)
class Affine:
    """A block reference's transform: ``apply(p) = matrix * p + offset``."""

    matrix: Matrix = _IDENTITY
    offset: Point = (0.0, 0.0, 0.0)

    @staticmethod
    def identity() -> Affine:
        return Affine()

    @staticmethod
    def insert(
        insertion: Point,
        scale: Point = (1.0, 1.0, 1.0),
        rotation: float = 0.0,
        normal: Point = (0.0, 0.0, 1.0),
        base: Point = (0.0, 0.0, 0.0),
    ) -> Affine:
        """Transform from a block definition's coordinates to where one reference puts them.

        ``insertion`` is the reference's insertion point in world coordinates,
        ``base`` the definition's base point. Order: move the base point to the
        origin, scale, rotate about Z, orient by ``normal``, move to ``insertion``.
        """
        cos, sin = math.cos(rotation), math.sin(rotation)
        scaling: Matrix = ((scale[0], 0.0, 0.0), (0.0, scale[1], 0.0), (0.0, 0.0, scale[2]))
        turning: Matrix = ((cos, -sin, 0.0), (sin, cos, 0.0), (0.0, 0.0, 1.0))
        matrix = _multiply(_object_axes(normal), _multiply(turning, scaling))
        moved_base = _transform(matrix, base)
        offset = (insertion[0] - moved_base[0], insertion[1] - moved_base[1], insertion[2] - moved_base[2])
        return Affine(matrix, offset)

    def then(self, inner: Affine) -> Affine:
        """The transform that applies ``inner`` first and this one after it."""
        moved = _transform(self.matrix, inner.offset)
        return Affine(
            _multiply(self.matrix, inner.matrix),
            (moved[0] + self.offset[0], moved[1] + self.offset[1], moved[2] + self.offset[2]),
        )

    def apply(self, point: Point) -> Point:
        moved = _transform(self.matrix, point)
        return (moved[0] + self.offset[0], moved[1] + self.offset[1], moved[2] + self.offset[2])

    @property
    def x_axis_angle(self) -> float:
        """Direction of the X axis seen in plan, in radians from 0 up to 2*pi."""
        return math.atan2(self.matrix[1][0], self.matrix[0][0]) % (2.0 * math.pi)

    @property
    def mirrored(self) -> bool:
        """True when the plan view is a mirror image."""
        return self.matrix[0][0] * self.matrix[1][1] - self.matrix[0][1] * self.matrix[1][0] < 0.0

    @property
    def uniform_scale(self) -> float | None:
        """The factor every length in the block's plane is multiplied by, otherwise None.

        There is one such factor only when the X and Y axes come out equally
        long and still at right angles. A stretched container that holds a
        turned block can give two equally long axes that are skewed; lengths
        then depend on their direction, so that is None as well.
        """
        x_axis = tuple(self.matrix[row][0] for row in range(3))
        y_axis = tuple(self.matrix[row][1] for row in range(3))
        x_length = math.sqrt(sum(part * part for part in x_axis))
        y_length = math.sqrt(sum(part * part for part in y_axis))
        if not math.isclose(x_length, y_length, rel_tol=1e-9, abs_tol=1e-12):
            return None
        skew = abs(sum(a * b for a, b in zip(x_axis, y_axis)))
        if skew > 1e-9 * x_length * y_length:
            return None
        return x_length


# --- outlines (closed polylines, possibly with arc segments) -----------------------

Vertex = tuple[float, float]
_EDGE_TOLERANCE = 1e-9


def _segments(
    vertices: Sequence[Vertex], bulges: Sequence[float] | None, closed: bool = True
) -> list[tuple[Vertex, Vertex, float]]:
    """(start, end, bulge) for every side. A bulge is tan(angle / 4); positive curves to the right."""
    count = len(vertices)
    last = count if closed else count - 1
    return [
        (
            (float(vertices[i][0]), float(vertices[i][1])),
            (float(vertices[(i + 1) % count][0]), float(vertices[(i + 1) % count][1])),
            float(bulges[i]) if bulges is not None and i < len(bulges) else 0.0,
        )
        for i in range(max(last, 0))
    ]


def _arc(start: Vertex, end: Vertex, bulge: float) -> tuple[Vertex, float]:
    """Centre and radius of the arc a bulged side follows."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    chord = math.hypot(dx, dy)
    # Unit vector to the right of the direction of travel; a positive bulge curves that way.
    right = (dy / chord, -dx / chord)
    along = chord * (bulge * bulge - 1.0) / (4.0 * bulge)
    centre = ((start[0] + end[0]) / 2.0 + right[0] * along, (start[1] + end[1]) / 2.0 + right[1] * along)
    return centre, chord * (1.0 + bulge * bulge) / (4.0 * abs(bulge))


def _side_of_chord(point: Vertex, start: Vertex, end: Vertex) -> float:
    """Positive when the point lies to the right of the direction start -> end."""
    return (end[1] - start[1]) * (point[0] - start[0]) - (end[0] - start[0]) * (point[1] - start[1])


def _on_segment(point: Vertex, start: Vertex, end: Vertex, tolerance: float) -> bool:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if length == 0.0:
        return math.hypot(point[0] - start[0], point[1] - start[1]) <= tolerance
    if abs(_side_of_chord(point, start, end)) / length > tolerance:
        return False
    along = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length
    return -tolerance <= along <= length + tolerance


def point_in_outline(
    point: Sequence[float],
    vertices: Sequence[Vertex],
    bulges: Sequence[float] | None = None,
) -> bool:
    """True when the point lies inside the closed outline or on its edge."""
    return point_position(point, vertices, bulges) != "outside"


def point_position(
    point: Sequence[float],
    vertices: Sequence[Vertex],
    bulges: Sequence[float] | None = None,
) -> str:
    """Where the point lies against the closed outline: ``inside``, ``edge`` or ``outside``.

    Arc sides are exact: the area between a side's chord and its arc is added
    or removed depending on which way the arc curves.
    """
    if len(vertices) < 3:
        return "outside"
    target = (float(point[0]), float(point[1]))
    scale = max(1.0, max(max(abs(x), abs(y)) for x, y in vertices))
    tolerance = _EDGE_TOLERANCE * scale
    inside = False
    for start, end, bulge in _segments(vertices, bulges):
        if start == end:
            continue
        if bulge == 0.0:
            if _on_segment(target, start, end, tolerance):
                return "edge"
        else:
            centre, radius = _arc(start, end, bulge)
            distance = math.hypot(target[0] - centre[0], target[1] - centre[1])
            side = _side_of_chord(target, start, end) * (1.0 if bulge > 0.0 else -1.0)
            if side >= -tolerance:
                if abs(distance - radius) <= tolerance:
                    return "edge"  # on the arc itself
                if distance < radius and side > tolerance:
                    inside = not inside  # between the chord and the arc
        # Ray casting against the straight chord.
        if (start[1] > target[1]) != (end[1] > target[1]):
            crossing = start[0] + (target[1] - start[1]) * (end[0] - start[0]) / (end[1] - start[1])
            if target[0] < crossing:
                inside = not inside
    return "inside" if inside else "outside"


def chords_cross(first: Sequence[Vertex], second: Sequence[Vertex]) -> bool:
    """True when a side of one closed outline really crosses a side of the other.

    Sides that only touch, or run along each other like the shared wall of two
    rooms, do not count. Arc sides are tested by their straight chord.
    """
    scale = max(1.0, *(max(abs(x), abs(y)) for x, y in (*first, *second)))
    tolerance = _EDGE_TOLERANCE * scale

    def off_line(point: Vertex, start: Vertex, end: Vertex) -> float:
        length = math.hypot(end[0] - start[0], end[1] - start[1])
        return _side_of_chord(point, start, end) / length

    for a_start, a_end, _bulge in _segments(first, None):
        if a_start == a_end:
            continue
        for b_start, b_end, _other in _segments(second, None):
            if b_start == b_end:
                continue
            one, two = off_line(b_start, a_start, a_end), off_line(b_end, a_start, a_end)
            three, four = off_line(a_start, b_start, b_end), off_line(a_end, b_start, b_end)
            if min(abs(one), abs(two), abs(three), abs(four)) <= tolerance:
                continue  # an end lies on the other side's line: touching, not crossing
            if (one > 0.0) != (two > 0.0) and (three > 0.0) != (four > 0.0):
                return True
    return False


def outline_area(vertices: Sequence[Vertex], bulges: Sequence[float] | None = None) -> float:
    """Area enclosed by the outline, arc sides included."""
    if len(vertices) < 3:
        return 0.0
    total = 0.0
    for start, end, bulge in _segments(vertices, bulges):
        total += (start[0] * end[1] - end[0] * start[1]) / 2.0
        if bulge != 0.0 and start != end:
            _centre, radius = _arc(start, end, bulge)
            angle = 4.0 * math.atan(abs(bulge))
            total += math.copysign(radius * radius / 2.0 * (angle - math.sin(angle)), bulge)
    return abs(total)


def outline_length(
    vertices: Sequence[Vertex], bulges: Sequence[float] | None = None, closed: bool = True
) -> float:
    """Length along the outline, arc sides included."""
    total = 0.0
    for start, end, bulge in _segments(vertices, bulges, closed):
        chord = math.hypot(end[0] - start[0], end[1] - start[1])
        if bulge == 0.0 or chord == 0.0:
            total += chord
        else:
            _centre, radius = _arc(start, end, bulge)
            total += radius * 4.0 * math.atan(abs(bulge))
    return total
