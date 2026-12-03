"""Live check: labels are found and replaced exactly, formatting stays, counts move as previewed.

Needs ZWCAD running and VERIFICATION_DIR/luminaire-containers.dwg. Works on a
throwaway copy with the write switch on (only here). Labels with a made-up
code are planted with plain ZWCAD calls: in the drawing (single-line,
multiline with formatting, one whose formatting interrupts the code, an
attribute value, a leader text where ZWCAD supports it) and inside a room
block that is placed several times. find_text and replace_text are then
compared with what was planted, and the raw strings are read back with plain
ZWCAD calls. The copy is closed without saving and deleted.

Usage:  python tests/live/live_text.py VERIFICATION_DIR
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

SOURCE, WORK = "luminaire-containers.dwg", "live-text-work.dwg"
ROOM = "ka1"
ONE, TWO, NINE, LONGER = "MCPT-1", "MCPT-2", "MCPT-9", "MCPT-11"
LAYER = "MCP-TEST-TEXT"
BASE = -987_000_000.0


def doubles(*values: float):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(float(value) for value in values))


def main(folder: Path) -> int:
    pythoncom.CoInitialize()
    app = win32com.client.GetActiveObject("ZWCAD.Application")
    settings = Settings(adapter="com", allow_write=True)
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

    def until_complete(call, *positional: object, **arguments: object) -> dict:
        started = time.perf_counter()
        for attempt in range(1, 41):
            result = call(*positional, **arguments)
            if result.get("complete", True) and result.get("nested_complete", True):
                if attempt > 1:
                    print(f"  ({call.__name__}: {time.perf_counter() - started:.0f}s, {attempt} calls)", flush=True)
                return result
        raise SystemExit(f"{call.__name__}: not complete after 40 calls")

    def labels(text: str, **arguments: object) -> tuple[int, int]:
        result = until_complete(lighting.find_text, text, **arguments)
        return result["objects"], result["labels"]

    previous = app.ActiveDocument.Name
    stale = find(WORK)
    if stale is not None:
        stale.Close(False)
    shutil.copyfile(folder / SOURCE, folder / WORK)
    work = None
    try:
        work = app.Documents.Open(str(folder / WORK))
        work.Activate()
        for _wait in range(50):
            if app.ActiveDocument.Name == WORK:
                break
            time.sleep(0.1)
        else:
            raise SystemExit(f"active document is {app.ActiveDocument.Name}, expected {WORK}")
        space = work.ModelSpace

        # ---- how often the room block is shown, counted here with plain ZWCAD calls
        contents: dict[str, list[str]] = {}

        def children(name: str) -> list[str]:
            if name not in contents:
                contents[name] = [e.Name for e in work.Blocks.Item(name) if e.ObjectName == "AcDbBlockReference"]
            return contents[name]

        occurrences: Counter = Counter()

        def walk(name: str, times: int) -> None:
            occurrences[name] += times
            for child, number in Counter(children(name)).items():
                walk(child, times * number)

        for entity in space:
            if entity.ObjectName == "AcDbBlockReference":
                walk(entity.Name, 1)
        copies = occurrences[ROOM]
        print(f"block {ROOM} is shown {copies} times", flush=True)

        existing = until_complete(lighting.find_text, "1-2")
        print(f"labels reading 1-2 already in the copy: {existing['objects']} objects, {existing['labels']} visible; by kind {existing['by_kind']}", flush=True)
        same("the made-up code is not in the drawing yet", labels(ONE, match="contains"), (0, 0))
        totals_before = until_complete(cad.count_block_references, scope="model", include_nested=True, limit=100000)["data"]

        # ---- plant labels with plain ZWCAD calls
        work.Layers.Add(LAYER)
        planted: dict[str, object] = {}

        def keep(key: str, entity) -> None:
            entity.Layer = LAYER
            planted[key] = entity

        keep("text", space.AddText(ONE, doubles(BASE, BASE, 0), 200.0))
        keep("mtext", space.AddMText(doubles(BASE + 5000, BASE, 0), 3000.0, "\\A1;" + ONE))
        keep("longer", space.AddText(LONGER, doubles(BASE + 10000, BASE, 0), 200.0))
        keep("font", space.AddMText(doubles(BASE + 15000, BASE, 0), 3000.0, "{\\fArial|b1|i0|c186|p34;" + TWO + "}"))
        keep("interrupted", space.AddMText(doubles(BASE + 20000, BASE, 0), 3000.0, "MCPT\\H0.5x;-1"))
        tag = work.Blocks.Add(doubles(0, 0, 0), "MCP-TEST-TAG")
        tag.AddCircle(doubles(0, 0, 0), 100.0)
        tag.AddAttribute(150.0, 0, "Number", doubles(0, 0, 0), "NUM", "x")
        tagged = space.InsertBlock(doubles(BASE + 25000, BASE, 0), "MCP-TEST-TAG", 1.0, 1.0, 1.0, 0.0)
        tagged.Layer = LAYER
        for attribute in tagged.GetAttributes():
            attribute.TextString = ONE
            attribute.Layer = LAYER
            planted["attribute"] = attribute
        room = work.Blocks.Item(ROOM)
        keep("room_mtext", room.AddMText(doubles(0, 0, 0), 3000.0, "\\A1;" + ONE))
        keep("room_text", room.AddText(TWO, doubles(0, 500, 0), 200.0))
        leader = 0
        try:
            created = space.AddMLeader(doubles(BASE + 30000, BASE, 0, BASE + 31000, BASE + 1000, 0), 0)
            mleader = created[0] if isinstance(created, tuple) else created
            mleader.TextString = ONE
            if str(mleader.TextString) != ONE:
                raise RuntimeError("leader text was not kept")
            keep("mleader", mleader)
            leader = 1
        except Exception as exc:
            print(f"  (leader text is not planted: this ZWCAD refused it: {exc})", flush=True)
        stored = {key: str(entity.TextString) for key, entity in planted.items()}
        print("planted, as ZWCAD stores them:", stored, flush=True)

        # ---- find_text
        same("whole match: objects and visible labels", labels(ONE), (5 + leader, 4 + leader + copies))
        same("contains match also finds the longer code", labels(ONE, match="contains"), (6 + leader, 5 + leader + copies))
        same("only in the drawing", labels(ONE, where="direct"), (4 + leader, 4 + leader))
        same("only inside blocks", labels(ONE, where="nested"), (1, copies))
        same("inside one named block", labels(TWO, where="nested", inside_blocks=[ROOM]), (1, copies))
        same("on another layer nothing is found", labels(ONE, layer="0"), (0, 0))
        same("letter case matters unless told otherwise", (labels(ONE.lower()), labels(ONE.lower(), case_sensitive=False)[0]), ((0, 0), 5 + leader))

        # ---- swap the two codes in one call
        swap = [{"find": ONE, "replace": TWO}, {"find": TWO, "replace": ONE}]
        preview = until_complete(lighting.replace_text, swap)
        same("preview: objects to change", preview["objects_to_change"], 4 + leader + 2)
        same("preview: visible labels affected", preview["labels_affected"], (3 + leader + copies) + (1 + copies))
        same("preview: the interrupted one is skipped", [(item["text"], item["reason"]) for item in preview["skipped"]], [(ONE, "formatting inside the match")])
        same("preview changed nothing", {key: str(entity.TextString) for key, entity in planted.items()}, stored)
        refused = lighting.replace_text(swap, dry_run=False)
        same("refused without confirm", refused.get("allowed"), False)
        done = until_complete(lighting.replace_text, swap, dry_run=False, confirm=True)
        same("objects changed", done["result"]["objects_changed"], 4 + leader + 2)
        same("visible labels changed", done["result"]["labels_changed"], preview["labels_affected"])
        same("nothing failed", done["result"]["failed"], [])
        expected = {
            key: value if key in {"interrupted", "longer"} else value.replace(ONE, "\0").replace(TWO, ONE).replace("\0", TWO)
            for key, value in stored.items()
        }
        same("raw strings read back with plain ZWCAD calls (formatting kept)", {key: str(entity.TextString) for key, entity in planted.items()}, expected)
        same("counts of the first code after the swap", labels(ONE), (2 + 1, 1 + copies + 1))
        same("counts of the second code after the swap", labels(TWO), (4 + leader, 3 + leader + copies))

        # ---- replace inside one block only
        inside = until_complete(
            lighting.replace_text, [{"find": TWO, "replace": NINE}], where="nested", inside_blocks=[ROOM], dry_run=False, confirm=True
        )
        same("inside the room block only: one object, every copy", (inside["result"]["objects_changed"], inside["result"]["labels_changed"]), (1, copies))
        same("the room's label now reads the new code", str(planted["room_mtext"].TextString), stored["room_mtext"].replace(ONE, NINE))
        same("labels in the drawing were left alone", labels(TWO), (3 + leader, 3 + leader))

        # ---- nothing else moved
        again = until_complete(lighting.find_text, "1-2")
        same("labels that were already in the drawing are untouched", (again["objects"], again["labels"]), (existing["objects"], existing["labels"]))
        totals_after = until_complete(cad.count_block_references, scope="model", include_nested=True, limit=100000)["data"]
        before = {row["block_name"]: row["total_count"] for row in totals_before}
        after = {row["block_name"]: row["total_count"] for row in totals_after if row["block_name"] != "MCP-TEST-TAG"}
        same("block counts are unchanged", after, before)
    finally:
        if work is not None:
            work.Close(False)
        for leftover in folder.glob("live-text-work.*"):
            leftover.unlink(missing_ok=True)
        again_active = find(previous)
        if again_active is not None:
            again_active.Activate()
    print("MATCH" if not failures else f"MISMATCH ({failures})", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
