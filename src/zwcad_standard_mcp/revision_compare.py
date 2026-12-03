"""What changed between two revisions of a drawing, from the real position of every symbol.

Plain arithmetic on ``Placement`` lists, so it is tested without ZWCAD.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from zwcad_standard_mcp.geometry import Point
from zwcad_standard_mcp.placements import Placement

COUNT_KEYS = ("before", "after", "unchanged", "added", "removed", "moved", "changed")
_ANGLE_TOLERANCE_DEGREES = 0.01
_SCALE_TOLERANCE = 1e-6
# Room for rounding in coordinates of a million units and more.
_SLACK = 1e-9
# Handles tell "moved" from "removed and added" only when the newer file is an edited copy of
# the older one. That is accepted when at least this share of the evidence says so.
_HANDLE_TRUST = 0.9


def _degrees(angle: float) -> float:
    value = round(math.degrees(angle) % 360.0, 3)
    return 0.0 if value >= 360.0 else value


def _differences(before: Placement, after: Placement, tolerance: float) -> list[dict[str, Any]]:
    """What differs between two occurrences that are the same symbol."""
    found: list[dict[str, Any]] = []
    if before.effective_layer.lower() != after.effective_layer.lower():
        found.append({"what": "layer", "before": before.effective_layer, "after": after.effective_layer})
    turn = abs(math.degrees(after.rotation - before.rotation)) % 360.0
    if min(turn, 360.0 - turn) > _ANGLE_TOLERANCE_DEGREES:
        found.append({"what": "rotation", "before": _degrees(before.rotation), "after": _degrees(after.rotation)})
    if (before.scale is None) != (after.scale is None) or (
        before.scale is not None
        and after.scale is not None
        and abs(before.scale - after.scale) > _SCALE_TOLERANCE * max(1.0, abs(before.scale), abs(after.scale))
    ):
        found.append({"what": "scale", "before": before.scale, "after": after.scale})
    if before.mirrored != after.mirrored:
        found.append({"what": "mirrored", "before": before.mirrored, "after": after.mirrored})
    if abs(before.position[2] - after.position[2]) > tolerance + _SLACK:
        found.append({"what": "elevation", "before": before.position[2], "after": after.position[2]})
    return found


def _where(placement: Placement) -> dict[str, Any]:
    return {
        "block_name": placement.block_name,
        "position": list(placement.position),
        "layer": placement.effective_layer,
        "path": placement.key,
        "containers": list(placement.containers),
    }


def compare_placements(
    before: Sequence[Placement],
    after: Sequence[Placement],
    tolerance: float = 1.0,
    offset: tuple[float, float] = (0.0, 0.0),
    use_handles: bool = True,
    top_before: Mapping[str, Point] | None = None,
    top_after: Mapping[str, Point] | None = None,
) -> dict[str, Any]:
    """Compare every symbol of the older revision with the newer one.

    A symbol of the same block at the same spot (X and Y within ``tolerance``,
    after taking ``offset`` off the newer drawing's coordinates) is the same
    symbol: ``unchanged``, or ``changed`` when its layer, rotation, size,
    mirroring or height differs. Among the rest, the same object (same handle
    chain and block name) is ``moved``; this needs the newer file to be an
    edited copy of the older one and is skipped with ``use_handles=False``.
    It is also skipped (``handles_used`` is then false) when the files do not
    show that: of the symbols found at the same spot fewer than nine in ten
    are the same object, or, with no spot in common, the shared handles
    belong to other blocks. A file that was exported again gets new handles,
    and one that happens to repeat is not a move.
    Everything else is ``added`` or ``removed``. Each symbol is accounted for
    exactly once, so per block ``unchanged + moved + changed + removed`` is the
    count before and ``unchanged + moved + changed + added`` the count after.

    When every symbol under one top-level block reference moved by the same
    amount, that is also reported once in ``containers_moved``. With
    ``top_before`` and ``top_after`` (handle of each top-level reference to
    its insertion point) the reference itself must have moved by that amount.

    Positions in the result are in each drawing's own coordinates.
    """
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be zero or a positive number.")
    shift_x, shift_y = float(offset[0]), float(offset[1])
    if not (math.isfinite(shift_x) and math.isfinite(shift_y)):
        raise ValueError("offset must be two numbers.")
    reach = tolerance + _SLACK
    cell = tolerance if tolerance > 0 else 1.0

    def spot(placement: Placement, newer: bool) -> tuple[float, float]:
        if newer:
            return placement.position[0] - shift_x, placement.position[1] - shift_y
        return placement.position[0], placement.position[1]

    names: dict[str, str] = {}
    for placement in (*before, *after):
        names.setdefault(placement.block_name.lower(), placement.block_name)
    summary = {name: dict.fromkeys(COUNT_KEYS, 0) for name in sorted(names.values(), key=lambda name: (name.lower(), name))}
    for placement in before:
        summary[names[placement.block_name.lower()]]["before"] += 1
    for placement in after:
        summary[names[placement.block_name.lower()]]["after"] += 1

    def group(placement: Placement) -> tuple[str, str]:
        return placement.block_name.lower(), placement.layout.lower()

    # ---- 1. same block at the same spot, nearest first, one to one
    grids: dict[tuple[str, str], dict[tuple[int, int], list[int]]] = {}
    for index, placement in enumerate(after):
        x, y = spot(placement, True)
        grids.setdefault(group(placement), {}).setdefault((math.floor(x / cell), math.floor(y / cell)), []).append(index)
    candidates: list[tuple[float, int, int, int]] = []
    for index, placement in enumerate(before):
        grid = grids.get(group(placement))
        if not grid:
            continue
        x, y = spot(placement, False)
        column, row = math.floor(x / cell), math.floor(y / cell)
        for near_column in (column - 1, column, column + 1):
            for near_row in (row - 1, row, row + 1):
                for other in grid.get((near_column, near_row), ()):
                    other_x, other_y = spot(after[other], True)
                    distance = math.hypot(other_x - x, other_y - y)
                    if distance <= reach:
                        same_object = 0 if after[other].key == placement.key else 1
                        candidates.append((distance, same_object, index, other))
    candidates.sort()
    partner_of_before: dict[int, int] = {}
    taken: set[int] = set()
    for _distance, _same_object, index, other in candidates:
        if index in partner_of_before or other in taken:
            continue
        partner_of_before[index] = other
        taken.add(other)

    changed: list[dict[str, Any]] = []
    stayed_under: set[str] = set()
    for index, other in partner_of_before.items():
        older, newer = before[index], after[other]
        name = names[older.block_name.lower()]
        differences = _differences(older, newer, tolerance)
        if differences:
            summary[name]["changed"] += 1
            changed.append({**_where(newer), "differences": differences})
        else:
            summary[name]["unchanged"] += 1
        if older.depth and newer.depth and older.handles[0] == newer.handles[0]:
            stayed_under.add(older.handles[0])

    # ---- 2. the same object somewhere else
    left_before = [index for index in range(len(before)) if index not in partner_of_before]
    left_after = [index for index in range(len(after)) if index not in taken]
    moved: list[dict[str, Any]] = []
    moved_pairs: list[tuple[Placement, Placement, tuple[float, float]]] = []
    same_spot = len(partner_of_before)
    same_object = sum(1 for index, other in partner_of_before.items() if before[index].key == after[other].key)
    by_key_after: dict[str, set[tuple[str, str]]] = {}
    for placement in after:
        by_key_after.setdefault(placement.key, set()).add(group(placement))
    shared = [placement for placement in before if placement.key in by_key_after]
    same_block = sum(1 for placement in shared if group(placement) in by_key_after[placement.key])
    if same_spot:
        trusted = same_object >= _HANDLE_TRUST * same_spot
    else:
        trusted = bool(shared) and same_block >= _HANDLE_TRUST * len(shared)
    handles_used = bool(use_handles and trusted)
    if handles_used:
        waiting: dict[tuple[tuple[str, str], str], list[int]] = {}
        for index in left_before:
            waiting.setdefault((group(before[index]), before[index].key), []).append(index)
        still_after: list[int] = []
        gone: set[int] = set()
        for other in left_after:
            queue = waiting.get((group(after[other]), after[other].key))
            if not queue:
                still_after.append(other)
                continue
            index = queue.pop(0)
            gone.add(index)
            older, newer = before[index], after[other]
            start, end = spot(older, False), spot(newer, True)
            vector = (end[0] - start[0], end[1] - start[1])
            record: dict[str, Any] = {
                "block_name": newer.block_name,
                "from": list(older.position),
                "to": list(newer.position),
                "distance": math.hypot(*vector),
                "path": newer.key,
                "containers": list(newer.containers),
            }
            differences = _differences(older, newer, tolerance)
            if differences:
                record["differences"] = differences
            moved.append(record)
            moved_pairs.append((older, newer, vector))
            summary[names[older.block_name.lower()]]["moved"] += 1
        left_before = [index for index in left_before if index not in gone]
        left_after = still_after

    # ---- 3. the rest
    removed = [_where(before[index]) for index in left_before]
    added = [_where(after[index]) for index in left_after]
    for record in removed:
        summary[names[record["block_name"].lower()]]["removed"] += 1
    for record in added:
        summary[names[record["block_name"].lower()]]["added"] += 1

    # ---- 4. whole containers that moved
    under: dict[str, list[tuple[Placement, Placement, tuple[float, float]]]] = {}
    for older, newer, vector in moved_pairs:
        if newer.depth:
            under.setdefault(newer.handles[0], []).append((older, newer, vector))
    containers_moved: list[dict[str, Any]] = []
    for handle, pairs in under.items():
        if handle in stayed_under:
            continue
        first = pairs[0][2]
        if any(math.hypot(vector[0] - first[0], vector[1] - first[1]) > reach for _older, _newer, vector in pairs):
            continue
        if top_before is not None and top_after is not None and handle in top_before and handle in top_after:
            own = (
                top_after[handle][0] - shift_x - top_before[handle][0],
                top_after[handle][1] - shift_y - top_before[handle][1],
            )
            if math.hypot(own[0] - first[0], own[1] - first[1]) > reach:
                continue
        by_block: dict[str, int] = {}
        for _older, newer, _vector in pairs:
            name = names[newer.block_name.lower()]
            by_block[name] = by_block.get(name, 0) + 1
        containers_moved.append(
            {
                "container": pairs[0][1].containers[0],
                "handle": handle,
                "vector": [first[0], first[1]],
                "distance": math.hypot(*first),
                "symbols": len(pairs),
                "by_block": dict(sorted(by_block.items(), key=lambda pair: pair[0].lower())),
            }
        )

    def order(record: dict[str, Any]) -> tuple[Any, ...]:
        position = record.get("position") or record.get("to")
        return (record["block_name"].lower(), position[0], position[1], record["path"])

    for records in (added, removed, moved, changed):
        records.sort(key=order)
    containers_moved.sort(key=lambda record: (record["container"].lower(), record["handle"]))
    totals = {key: sum(row[key] for row in summary.values()) for key in COUNT_KEYS}
    return {
        "summary": summary,
        "totals": totals,
        "added": added,
        "removed": removed,
        "moved": moved,
        "changed": changed,
        "containers_moved": containers_moved,
        "shared_handles": len({placement.key for placement in before} & {placement.key for placement in after}),
        "handles_used": handles_used,
        "handle_evidence": {"same_spot": same_spot, "same_spot_same_object": same_object},
    }
