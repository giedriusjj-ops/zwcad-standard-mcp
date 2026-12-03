"""Live check: planted rule violations are reported exactly, and the layer fix repairs them.

Needs ZWCAD running and VERIFICATION_DIR/luminaire-containers.dwg. The script
works on a throwaway copy with the write switch on (only here): it adds
luminaires on wrong, off, frozen and locked layers, duplicates, resized,
stretched and mirrored ones, and moves one luminaire inside a room block to a
wrong layer, all with plain ZWCAD calls. Then it compares check_block_rules
with what it planted, runs fix_block_layers and checks again, also by reading
the layers back with plain ZWCAD calls. The copy is closed without saving and
deleted.

Usage:  python tests/live/live_rules.py VERIFICATION_DIR
"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pythoncom
import win32com.client

from zwcad_standard_mcp.adapters.factory import build_adapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.services import CadService, LightingService

SOURCE, WORK = "luminaire-containers.dwg", "live-rules-work.dwg"
LUMINAIRE, RIGHT = "392 - LIGHT", "LIGHT"
WRONG, OFF, FROZEN, LOCKED = "MCP-TEST-WRONG", "MCP-TEST-OFF", "MCP-TEST-FROZEN", "MCP-TEST-LOCKED"
RULES = [
    {"type": "layer", "name_pattern": LUMINAIRE, "layers": [RIGHT]},
    {"type": "duplicates", "name_pattern": LUMINAIRE, "tolerance": 1.0},
    {"type": "scale", "name_pattern": LUMINAIRE},
    {"type": "scale", "name_pattern": LUMINAIRE, "allow_mirrored": False},
    {"type": "hidden", "name_pattern": LUMINAIRE},
]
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
        for _attempt in range(30):
            result = call(*positional, **arguments)
            if result.get("complete", True) and result.get("nested_complete", True):
                return result
        raise SystemExit(f"{call.__name__}: not complete after 30 calls")

    def violations() -> list[int]:
        return [rule["violations"] for rule in until_complete(lighting.check_block_rules, RULES, limit=5)["rules"]]

    def totals() -> dict:
        result = until_complete(cad.count_block_references, scope="model", include_nested=True, limit=100000)
        return {row["block_name"]: row["total_count"] for row in result["data"]}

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

        baseline = violations()
        print("before planting, violations per rule:", baseline, flush=True)
        same("no luminaire is on a wrong layer to begin with", baseline[0], 0)
        containers = until_complete(lighting.count_blocks_by_area, name_patterns=[LUMINAIRE], group_by="container")
        copies = {group["container"]: group["copies"] for group in containers["groups"]}

        # ---- plant the violations with plain ZWCAD calls
        for layer in (WRONG, OFF, FROZEN, LOCKED):
            work.Layers.Add(layer)
        count = 0

        def insert(layer: str, dx: float = 0.0, scale: tuple[float, float, float] = (1.0, 1.0, 1.0), spot: int | None = None):
            nonlocal count
            if spot is None:
                count += 1
                spot = count
            reference = space.InsertBlock(doubles(BASE + 10_000.0 * spot + dx, BASE, 0), LUMINAIRE, *scale, 0.0)
            reference.Layer = layer
            return reference, spot

        wrong = [insert(WRONG) for _ in range(3)]
        insert(RIGHT, spot=wrong[0][1])  # two more on top of the first wrong one
        insert(RIGHT, spot=wrong[0][1])
        insert(RIGHT, dx=0.5, spot=wrong[1][1])  # half a unit from the second: a duplicate at tolerance 1
        insert(RIGHT, dx=5.0, spot=wrong[2][1])  # five units from the third: not a duplicate
        insert(RIGHT, scale=(2.0, 2.0, 2.0))
        insert(RIGHT, scale=(1.0, 2.0, 1.0))
        insert(RIGHT, scale=(-1.0, 1.0, 1.0))
        hidden_off, _ = insert(OFF)
        hidden_frozen, _ = insert(FROZEN)
        locked, _ = insert(LOCKED)
        work.Layers.Item(OFF).LayerOn = False
        work.Layers.Item(FROZEN).Freeze = True
        work.Layers.Item(LOCKED).Lock = True

        room, inner = None, None
        for name in sorted(copies):
            for entity in work.Blocks.Item(name):
                if entity.ObjectName == "AcDbBlockReference" and entity.Name == LUMINAIRE:
                    room, inner = name, entity
                    break
            if inner is not None:
                break
        if inner is None:
            raise SystemExit("no room block holds the luminaire directly")
        inner_before = str(inner.Layer)
        inner.Layer = WRONG
        print(f"planted; inside block {room} ({copies[room]} placed copies) one luminaire went from layer {inner_before} to {WRONG}", flush=True)

        before = totals()
        planted = [
            3 + 3 + copies[room],  # wrong, off, frozen, locked layers and the room's luminaire
            3,  # two on one spot, one within tolerance
            2,  # resized, stretched
            3,  # the same plus the mirrored one
            2,  # off, frozen
        ]
        same("violations per rule after planting", violations(), [b + p for b, p in zip(baseline, planted)])

        # ---- the fix
        preview = until_complete(lighting.fix_block_layers, LUMINAIRE, RIGHT, where="all")
        same("preview: direct references to change", preview["direct"]["references_to_change"], 6)
        same("preview: references inside blocks to change", preview["nested"]["references_to_change"], 1)
        same("preview: placed symbols that change affects", preview["nested"]["symbols_affected"], copies[room])
        same("preview changed nothing", [str(wrong[0][0].Layer), str(inner.Layer)], [WRONG, WRONG])

        refused = lighting.fix_block_layers(LUMINAIRE, RIGHT, where="all", dry_run=False)
        same("refused without confirm", (refused.get("allowed"), str(inner.Layer)), (False, WRONG))

        fixed = until_complete(lighting.fix_block_layers, LUMINAIRE, RIGHT, where="all", dry_run=False, confirm=True)
        same("references changed", fixed["result"]["references_changed"], 6)
        same("the one on the locked layer is reported as failed", [item["handle"] for item in fixed["result"]["failed"]], [str(locked.Handle)])
        same(
            "layers read back with plain ZWCAD calls",
            [str(item.Layer) for item in (wrong[0][0], wrong[1][0], wrong[2][0], hidden_off, hidden_frozen, inner, locked)],
            [RIGHT] * 6 + [LOCKED],
        )
        after = violations()
        same("layer violations left: only the locked one", after[0], baseline[0] + 1)
        same("hidden symbols are visible again", after[4], baseline[4])
        same("duplicates and scale are reported only, not changed", after[1:4], [b + p for b, p in zip(baseline[1:4], planted[1:4])])
        same("every total is unchanged by the fix", totals(), before)
    finally:
        if work is not None:
            work.Close(False)
        for leftover in folder.glob("live-rules-work.*"):
            leftover.unlink(missing_ok=True)
        again = find(previous)
        if again is not None:
            again.Activate()
    print("MATCH" if not failures else f"MISMATCH ({failures})", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
