"""Live check: an answer always reflects the drawing as it is now, also right after a manual edit.

Needs ZWCAD running and VERIFICATION_DIR/luminaire-containers.dwg. On a
throwaway copy the script places, with plain ZWCAD calls, a zone outline with
one luminaire inside, a text, and cable geometry (a line, a circle, an old
style 2D polyline, a 3D polyline and a block that holds a line), and a tag
block with its own base point that holds the zone's label. It asks the
tools the way the server does (through the tool wrapper), then edits those
same objects by hand -- nothing is added or removed, so the drawing looks the
same from outside -- and asks again. Every second answer must show the edit.
The write switch stays off; the copy is closed without saving and deleted.

Usage:  python tests/live/live_fresh.py VERIFICATION_DIR
"""

from __future__ import annotations

import math
import shutil
import sys
import time
from pathlib import Path

import pythoncom
import win32com.client

from zwcad_standard_mcp.adapters.factory import build_adapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.services import CadService, LightingService
from zwcad_standard_mcp.tools.common import invoke

SOURCE, WORK = "luminaire-containers.dwg", "live-fresh-work.dwg"
LUMINAIRE = "392 - LIGHT"
ZONE, SYMBOLS, OTHER, TEXTS, CABLE = "MCPF-ZONE", "MCPF-SYMBOLS", "MCPF-OTHER", "MCPF-TEXT", "MCPF-CABLE"
LABELS, RUN_BLOCK, TAG_BLOCK = "MCPF-LABEL", "MCPF-RUN", "MCPF-TAG"
TAG_BASE = 500_000.0
BASE = -876_000_000.0


def doubles(*values: float):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(float(value) for value in values))


def main(folder: Path) -> int:
    pythoncom.CoInitialize()
    app = win32com.client.GetActiveObject("ZWCAD.Application")
    settings = Settings(adapter="com", allow_write=False)
    adapter = build_adapter(settings)
    cad = CadService(adapter, settings)
    lighting = LightingService(adapter, settings, cad)
    failures = 0

    def same(what: str, found: object, expected: object) -> None:
        nonlocal failures
        ok = found == expected
        failures += not ok
        print(f"  {'ok   ' if ok else 'WRONG'} {what}: {found!r}" + ("" if ok else f" (expected {expected!r})"), flush=True)

    def close(what: str, found: float | None, expected: float) -> None:
        nonlocal failures
        ok = found is not None and math.isclose(found, expected, rel_tol=1e-9, abs_tol=1e-6)
        failures += not ok
        print(f"  {'ok   ' if ok else 'WRONG'} {what}: {found!r}" + ("" if ok else f" (expected {expected!r})"), flush=True)

    def find(name: str):
        for index in range(app.Documents.Count):
            if app.Documents.Item(index).Name == name:
                return app.Documents.Item(index)
        return None

    def activate(document) -> None:
        document.Activate()
        for _wait in range(100):
            if app.ActiveDocument.Name == document.Name:
                return
            time.sleep(0.1)
        raise SystemExit(f"active document is {app.ActiveDocument.Name}, expected {document.Name}")

    def ask(call, *positional: object, **arguments: object) -> dict:
        """One question, asked the way the server asks it, repeated until the answer is complete."""
        started = time.perf_counter()
        for attempt in range(1, 61):
            result = invoke(call, *positional, **arguments)
            if not result.get("success", True):
                raise SystemExit(f"{call.__name__} failed: {result}")
            if result.get("complete", True):
                print(f"  ({call.__name__}: {time.perf_counter() - started:.0f}s, {attempt} call(s))", flush=True)
                return result
        raise SystemExit(f"{call.__name__}: not complete after 60 calls")

    def answers(outline_handle: str) -> dict:
        zones = ask(lighting.count_blocks_by_area, [LUMINAIRE], area_layer=ZONE, label_layer=LABELS)
        zone = next(group for group in zones["groups"] if group["area"] == outline_handle)
        on_layer = ask(lighting.count_blocks_by_area, [LUMINAIRE], group_by="container", layer=SYMBOLS)
        area = ask(lighting.measure_areas, ZONE)
        outline = next(item for item in area["outlines"] if item["handle"] == outline_handle)
        first = ask(lighting.find_text, "MCPF-1")
        second = ask(lighting.find_text, "MCPF-2")
        lengths = ask(lighting.measure_lengths, CABLE)
        cable = next((row for row in lengths["layers"] if row["layer"] == CABLE), None)
        return {
            "in_zone": zone["total"],
            "zone_label": zone["label"],
            "all": zones["total"],
            "on_layer": on_layer["total"],
            "area": outline["area"],
            "texts": (first["objects"], second["objects"]),
            "direct": cable["direct_length"] if cable else None,
            "nested": cable["nested_length"] if cable else None,
            "not_measured": lengths["not_measured"]["curves"],
        }

    previous = app.ActiveDocument.Name
    stale = find(WORK)
    if stale is not None:
        stale.Close(False)
    shutil.copyfile(folder / SOURCE, folder / WORK)
    work = None
    try:
        work = app.Documents.Open(str(folder / WORK))
        activate(work)
        time.sleep(2.0)
        space = work.ModelSpace
        for layer in (ZONE, SYMBOLS, OTHER, TEXTS, CABLE, LABELS):
            work.Layers.Add(layer)

        # ---- what is planted
        outline = space.AddLightWeightPolyline(doubles(BASE, BASE, BASE + 10_000, BASE, BASE + 10_000, BASE + 8_000, BASE, BASE + 8_000))
        outline.Closed = True
        outline.Layer = ZONE
        luminaire = space.InsertBlock(doubles(BASE + 5_000, BASE + 4_000, 0), LUMINAIRE, 1.0, 1.0, 1.0, 0.0)
        luminaire.Layer = SYMBOLS
        label = space.AddText("MCPF-1", doubles(BASE, BASE - 5_000, 0), 250.0)
        label.Layer = TEXTS
        far = BASE - 100_000
        line = space.AddLine(doubles(far, far, 0), doubles(far + 1_000, far, 0))
        circle = space.AddCircle(doubles(far, far + 5_000, 0), 500.0)
        flat = space.AddPolyline(doubles(far, far + 10_000, 0, far + 1_000, far + 10_000, 0, far + 1_000, far + 11_000, 0))
        solid = space.Add3DPoly(doubles(far, far + 20_000, 0, far, far + 23_000, 0, far, far + 23_000, 4_000))
        for entity in (line, circle, flat, solid):
            entity.Layer = CABLE
        run = work.Blocks.Add(doubles(0, 0, 0), RUN_BLOCK)
        inner = run.AddLine(doubles(0, 0, 0), doubles(2_500, 0, 0))
        inner.Layer = CABLE
        space.InsertBlock(doubles(far, far + 30_000, 0), RUN_BLOCK, 1.0, 1.0, 1.0, 0.0)
        # A tag block whose base point is far from its origin, holding the zone's label.
        tag = work.Blocks.Add(doubles(TAG_BASE, 0, 0), TAG_BLOCK)
        name = tag.AddText("MCPF-ROOM", doubles(TAG_BASE + 100, 100, 0), 250.0)
        name.Layer = LABELS
        placed_tag = space.InsertBlock(doubles(BASE + 2_000, BASE + 2_000, 0), TAG_BLOCK, 1.0, 1.0, 1.0, 0.0)
        pieces = placed_tag.Explode()
        shown_at = [round(float(value), 3) for value in pieces[0].InsertionPoint[:2]]
        for piece in pieces:
            piece.Delete()
        same("ZWCAD itself shows the tag's text inside the zone", shown_at, [BASE + 2_100, BASE + 2_100])
        outline_handle = str(outline.Handle)
        print(f"planted in {WORK}; ZWCAD's own object names: {flat.ObjectName}, {solid.ObjectName}", flush=True)

        def own_lengths() -> float:
            return float(line.Length) + float(circle.Circumference) + float(flat.Length) + float(solid.Length)

        # ---- first answers
        print("before the edit", flush=True)
        before = answers(outline_handle)
        same("the luminaire is counted in its zone", before["in_zone"], 1)
        same("the zone is named by the text in the tag block (block base point respected)", before["zone_label"], "MCPF-ROOM")
        same("one luminaire is on the symbol layer", before["on_layer"], 1)
        close("zone area as ZWCAD gives it", before["area"], float(outline.Area))
        same("the text is found under its first value only", before["texts"], (1, 0))
        close("line + circle + 2D polyline + 3D polyline, as ZWCAD gives them", before["direct"], own_lengths())
        close("the line inside the block", before["nested"], 2_500.0)
        same("nothing on the cable layer is left unmeasured", before["not_measured"].get(CABLE, 0), 0)

        # ---- the same objects edited by hand: nothing added, nothing removed
        counts = (int(space.Count), int(work.Blocks.Count))
        luminaire.Move(doubles(0, 0, 0), doubles(50_000, 0, 0))
        luminaire.Layer = OTHER
        outline.Coordinates = doubles(BASE, BASE, BASE + 20_000, BASE, BASE + 20_000, BASE + 8_000, BASE, BASE + 8_000)
        label.TextString = "MCPF-2"
        line.EndPoint = doubles(far + 7_000, far, 0)
        circle.Radius = 800.0
        inner.EndPoint = doubles(4_000, 0, 0)
        same("the edit added and removed nothing", (int(space.Count), int(work.Blocks.Count)), counts)

        print("after the edit", flush=True)
        after = answers(outline_handle)
        same("the same number of luminaires in the drawing", after["all"], before["all"])
        same("the moved luminaire is no longer in the zone", after["in_zone"], 0)
        same("no luminaire is left on the symbol layer", after["on_layer"], 0)
        close("the stretched zone has its new area", after["area"], float(outline.Area))
        same("the text is found under its new value only", after["texts"], (0, 1))
        close("the lengthened line and the larger circle are measured", after["direct"], own_lengths())
        close("the lengthened line inside the block", after["nested"], 4_000.0)
        same("the area and the lengths really changed", (after["area"] != before["area"], after["direct"] != before["direct"]), (True, True))
    finally:
        if work is not None:
            work.Close(False)
        for leftover in folder.glob("live-fresh-work.*"):
            leftover.unlink(missing_ok=True)
        again_active = find(previous)
        if again_active is not None:
            again_active.Activate()
    print("MATCH" if not failures else f"MISMATCH ({failures})", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
