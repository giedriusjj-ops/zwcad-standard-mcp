"""Live check: positions of nested blocks equal ZWCAD's own explode.

Needs ZWCAD running and two drawings in VERIFICATION_DIR:
  luminaire-containers.dwg           luminaires only inside container blocks
  luminaire-containers-exploded.dwg  the same drawing exploded by ZWCAD until
                                     every luminaire is a direct reference
Nothing is modified. Usage:  python tests/live/live_placements.py VERIFICATION_DIR
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

import pythoncom
import win32com.client

from zwcad_standard_mcp.adapters.factory import build_adapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.placements import expand_placements, pattern_matcher

NESTED, EXPLODED = "luminaire-containers.dwg", "luminaire-containers-exploded.dwg"
EXPECTED = {"392 - LIGHT": 605, "spot light symbol": 294}
TOLERANCE = 0.01


def main(folder: Path) -> int:
    pythoncom.CoInitialize()
    app = win32com.client.GetActiveObject("ZWCAD.Application")
    adapter = build_adapter(Settings(adapter="com", allow_write=False))

    def use(name: str) -> None:
        for index in range(app.Documents.Count):
            if app.Documents.Item(index).Name == name:
                app.Documents.Item(index).Activate()
                break
        else:
            app.Documents.Open(str(folder / name)).Activate()
        for _wait in range(100):
            if app.ActiveDocument.Name == name:
                break
            time.sleep(0.1)
        if app.ActiveDocument.Name != name:
            raise SystemExit(f"active document is {app.ActiveDocument.Name}, expected {name}")

    def positions(name: str) -> dict[str, list]:
        use(name)
        started = time.perf_counter()
        for attempt in range(1, 13):
            sources = adapter.block_placement_sources("model", list(EXPECTED))
            if sources["complete"]:
                break
            print(f"  {name}: reading block definitions, call {attempt}", flush=True)
        else:
            raise SystemExit(f"{name}: not complete after 12 calls")
        placements, not_expanded = expand_placements(
            sources["top"], sources["definitions"], pattern_matcher(list(EXPECTED))
        )
        print(
            f"  {name}: {len(placements)} placements, {len(not_expanded)} not expanded, "
            f"{time.perf_counter() - started:.1f}s",
            flush=True,
        )
        found: dict[str, list] = {block: [] for block in EXPECTED}
        for item in placements:
            found[item.block_name].append(item)
        return found

    nested = positions(NESTED)
    exploded = positions(EXPLODED)
    failures = 0
    for block, expected in EXPECTED.items():
        ours = [item.position for item in nested[block] if item.depth > 0]
        theirs = [item.position for item in exploded[block] if item.depth == 0]
        print(f"{block}: nested {len(ours)}, exploded {len(theirs)}, expected {expected}", flush=True)
        if len(ours) != expected or len(theirs) != expected:
            failures += 1
            continue
        unused = list(theirs)
        misses = []
        for point in ours:
            nearest = min(unused, key=lambda other: math.dist(point[:2], other[:2]))
            if math.dist(point[:2], nearest[:2]) <= TOLERANCE:
                unused.remove(nearest)
            else:
                misses.append((point, nearest, math.dist(point[:2], nearest[:2])))
        if misses:
            failures += 1
            print(f"  {len(misses)} positions without a partner; first ten:", flush=True)
            for point, nearest, distance in misses[:10]:
                print(f"    ours {point[0]:.2f},{point[1]:.2f}  nearest {nearest[0]:.2f},{nearest[1]:.2f}  off by {distance:.2f}")
        else:
            print(f"  every position has a partner within {TOLERANCE}", flush=True)
    print("MATCH" if not failures else "MISMATCH", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
