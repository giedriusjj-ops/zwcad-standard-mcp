"""Live check: known edits between two open revisions are reported exactly, and nothing is modified.

Needs ZWCAD running and VERIFICATION_DIR/luminaire-containers.dwg. Two
throwaway copies are opened and three luminaires are placed directly in both
(the test drawing has none), which gives them the same handles. The second
copy is then edited with plain ZWCAD calls: three luminaires added, two of the
planted ones deleted, one moved, and one room block moved. The
write switch stays off: the comparison only reads. The result is compared with
what was edited; both drawings and both files must be as they were, and the
drawing that was active must be active again. Both copies are closed without
saving and deleted.

Usage:  python tests/live/live_compare.py VERIFICATION_DIR
"""

from __future__ import annotations

import shutil
import sys
import time
from collections import Counter
from pathlib import Path

import pythoncom
import win32com.client

from zwcad_standard_mcp.adapters.factory import build_adapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.services import CadService, LightingService

SOURCE, OLDER, NEWER, REPORT = "luminaire-containers.dwg", "live-compare-a.dwg", "live-compare-b.dwg", "live-compare-changes.xlsx"
LUMINAIRES = ["392 - LIGHT", "spot light symbol"]
BASE = -987_000_000.0
ROOM_MOVE = (10_000_000.0, 5_000_000.0)
ONE_MOVE = (0.0, -9_000_000.0)


def doubles(*values: float):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(float(value) for value in values))


def main(folder: Path) -> int:
    pythoncom.CoInitialize()
    app = win32com.client.GetActiveObject("ZWCAD.Application")
    settings = Settings(adapter="com", allow_write=False, allowed_dirs=(str(folder),))
    adapter = build_adapter(settings)
    cad = CadService(adapter, settings)
    lighting = LightingService(adapter, settings, cad)
    failures = 0

    def same(what: str, found: object, expected: object) -> None:
        nonlocal failures
        ok = found == expected
        failures += not ok
        print(f"  {'ok   ' if ok else 'WRONG'} {what}: {found!r}" + ("" if ok else f" (expected {expected!r})"), flush=True)

    def find(name: str):
        for index in range(app.Documents.Count):
            if app.Documents.Item(index).Name == name:
                return app.Documents.Item(index)
        return None

    def activate(document) -> None:
        document.Activate()
        for _wait in range(50):
            if app.ActiveDocument.Name == document.Name:
                return
            time.sleep(0.1)
        raise SystemExit(f"active document is {app.ActiveDocument.Name}, expected {document.Name}")

    def until_complete(call, *positional: object, **arguments: object) -> dict:
        started = time.perf_counter()
        for attempt in range(1, 61):
            result = call(*positional, **arguments)
            if result.get("complete", True) and result.get("nested_complete", True):
                print(f"  ({call.__name__}: {time.perf_counter() - started:.0f}s, {attempt} calls)", flush=True)
                return result
            print(f"    ... {result.get('progress', 'reading')}", flush=True)
        raise SystemExit(f"{call.__name__}: not complete after 60 calls")

    def state(document) -> tuple:
        return (int(document.ModelSpace.Count), int(document.Blocks.Count), str(document.GetVariable("DBMOD")), bool(document.Saved))

    previous = app.ActiveDocument.Name
    for name in (OLDER, NEWER):
        stale = find(name)
        if stale is not None:
            stale.Close(False)
        shutil.copyfile(folder / SOURCE, folder / name)
    (folder / REPORT).unlink(missing_ok=True)
    older = newer = None
    try:
        # One drawing at a time: ZWCAD 2020 crashed when a second drawing was opened while the first was still loading.
        def plant(document) -> list:
            return [
                document.ModelSpace.InsertBlock(doubles(BASE + 10_000.0 * number, BASE + 50_000.0, 0), LUMINAIRES[number % 2], 1.0, 1.0, 1.0, 0.0)
                for number in range(3)
            ]

        older = app.Documents.Open(str(folder / OLDER))
        activate(older)
        time.sleep(2.0)
        planted_older = [str(entity.Handle) for entity in plant(older)]
        newer = app.Documents.Open(str(folder / NEWER))
        activate(newer)
        time.sleep(2.0)
        direct = plant(newer)
        same("the planted luminaires have the same handles in both copies", [str(entity.Handle) for entity in direct], planted_older)
        space = newer.ModelSpace

        # ---- what each block holds, counted here with plain ZWCAD calls
        contents: dict[str, list[str]] = {}

        def children(name: str) -> list[str]:
            if name not in contents:
                contents[name] = [e.Name for e in newer.Blocks.Item(name) if e.ObjectName == "AcDbBlockReference"]
            return contents[name]

        def inside(name: str) -> Counter:
            found: Counter = Counter()
            for child in children(name):
                if child in LUMINAIRES:
                    found[child] += 1
                found.update(inside(child))
            return found

        rooms = [
            entity
            for entity in space
            if entity.ObjectName == "AcDbBlockReference"
            and entity.Name not in LUMINAIRES
            and 2 <= sum(inside(entity.Name).values()) <= 60
        ]
        print(f"room blocks to choose from: {len(rooms)}", flush=True)
        if not rooms:
            raise SystemExit("the test drawing needs one room block that holds luminaires")

        # ---- edit the newer copy
        expected = {name: Counter() for name in LUMINAIRES}
        added_points = []
        for number in range(3):
            point = (BASE + 10_000.0 * number, BASE, 0.0)
            space.InsertBlock(doubles(*point), LUMINAIRES[0], 1.0, 1.0, 1.0, 0.0)
            added_points.append([point[0], point[1]])
            expected[LUMINAIRES[0]]["added"] += 1
        removed_points = []
        for entity in direct[:2]:
            removed_points.append([round(float(value), 6) for value in entity.InsertionPoint[:2]])
            expected[str(entity.Name)]["removed"] += 1
            entity.Delete()
        single = direct[2]
        single_handle, single_from = str(single.Handle), [float(value) for value in single.InsertionPoint]
        single.Move(doubles(0, 0, 0), doubles(ONE_MOVE[0], ONE_MOVE[1], 0))
        expected[str(single.Name)]["moved"] += 1
        room = rooms[0]
        room_handle, room_name, room_holds = str(room.Handle), str(room.Name), inside(room.Name)
        room.Move(doubles(0, 0, 0), doubles(ROOM_MOVE[0], ROOM_MOVE[1], 0))
        for name, number in room_holds.items():
            expected[name]["moved"] += number
        print(
            f"edited {NEWER}: 3 added, 2 removed, 1 moved (handle {single_handle}), "
            f"room block {room_name} (handle {room_handle}, holds {dict(room_holds)}) moved",
            flush=True,
        )

        activate(older)
        counted = until_complete(cad.count_block_references, scope="model", include_nested=True, limit=100000)["data"]
        totals = {row["block_name"]: row["total_count"] for row in counted if row["block_name"] in LUMINAIRES}
        states = (state(older), state(newer))
        stamps = [(folder / name).stat().st_mtime_ns for name in (OLDER, NEWER)]

        # ---- the comparison
        result = until_complete(lighting.compare_block_placements, OLDER, NEWER, LUMINAIRES)
        summary = {row["block_name"]: row for row in result["summary"]}
        for name in LUMINAIRES:
            row, edits = summary[name], expected[name]
            same(
                f"{name}: before, after, unchanged, added, removed, moved, changed",
                tuple(row[key] for key in ("before", "after", "unchanged", "added", "removed", "moved", "changed")),
                (
                    totals[name],
                    totals[name] + edits["added"] - edits["removed"],
                    totals[name] - edits["removed"] - edits["moved"],
                    edits["added"],
                    edits["removed"],
                    edits["moved"],
                    0,
                ),
            )
        same("added where they were inserted", sorted(item["position"][:2] for item in result["added"]), sorted(added_points))
        same(
            "removed where they were deleted",
            sorted([round(value, 6) for value in item["position"][:2]] for item in result["removed"]),
            sorted(removed_points),
        )
        alone = [item for item in result["moved"] if item["path"] == single_handle]
        same("the single moved luminaire", [(len(alone), round(alone[0]["distance"], 3))] if alone else [], [(1, abs(ONE_MOVE[1]))])
        same("it is reported from where it was", [round(value, 6) for value in alone[0]["from"]], [round(value, 6) for value in single_from])
        same(
            "the room block is summarised once",
            [(item["container"], item["handle"], item["symbols"], [round(value, 3) for value in item["vector"]], item["by_block"]) for item in result["containers_moved"]],
            [(room_name, room_handle, sum(room_holds.values()), [ROOM_MOVE[0], ROOM_MOVE[1]], dict(sorted(room_holds.items(), key=lambda pair: pair[0].lower())))],
        )
        same("nothing is cut off", "truncated" in result, False)
        same("the drawing that was active is active again", (result["active_document"], app.ActiveDocument.Name), (OLDER, OLDER))
        same("neither drawing was modified", (state(older), state(newer)), states)
        same("neither file was written", [(folder / name).stat().st_mtime_ns for name in (OLDER, NEWER)], stamps)

        # ---- a second call is answered from what was read, and other options
        started = time.perf_counter()
        again = lighting.compare_block_placements(OLDER, NEWER, LUMINAIRES)
        print(f"  (second call: {time.perf_counter() - started:.1f}s)", flush=True)
        same("a second call gives the same totals", again["totals"], result["totals"])
        loose = until_complete(lighting.compare_block_placements, OLDER, NEWER, LUMINAIRES, use_handles=False)
        moved = sum(edits["moved"] for edits in expected.values())
        same(
            "without handles every move is one removed and one added",
            (loose["totals"]["moved"], loose["totals"]["added"], loose["totals"]["removed"], loose["containers_moved"]),
            (0, 3 + moved, 2 + moved, []),
        )
        reverse = until_complete(lighting.compare_block_placements, NEWER, OLDER, LUMINAIRES)
        same(
            "the other way round added and removed swap",
            (reverse["totals"]["added"], reverse["totals"]["removed"], reverse["totals"]["moved"]),
            (2, 3, moved),
        )

        # ---- the optional file, with the write switch off
        preview = until_complete(lighting.compare_block_placements, OLDER, NEWER, LUMINAIRES, file_path=str(folder / REPORT))
        same("file preview writes nothing", (preview["dry_run"], (folder / REPORT).exists()), (True, False))
        written = until_complete(
            lighting.compare_block_placements, OLDER, NEWER, LUMINAIRES, file_path=str(folder / REPORT), dry_run=False, confirm=True
        )
        same("the file is written", (written["success"], (folder / REPORT).stat().st_size == written["size_bytes"] > 0), (True, True))
        same("still unmodified at the end", (state(older), state(newer), app.ActiveDocument.Name), (*states, OLDER))
    finally:
        for document in (newer, older):
            if document is not None:
                document.Close(False)
        for leftover in [*folder.glob("live-compare-a.*"), *folder.glob("live-compare-b.*"), folder / REPORT]:
            leftover.unlink(missing_ok=True)
        again_active = find(previous)
        if again_active is not None:
            again_active.Activate()
    print("MATCH" if not failures else f"MISMATCH ({failures})", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
