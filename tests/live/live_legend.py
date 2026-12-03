"""Live check: the legend table holds exactly the counted quantities and changes no count.

Needs ZWCAD running and VERIFICATION_DIR/luminaire-containers.dwg. Works on a
throwaway copy with the write switch on (only here). A legend is drawn without
and then with sample symbols; the table is read back cell by cell with plain
ZWCAD calls, the samples are checked to lie inside their cells, and the block
counts are compared with the counts from before. The copy is closed without
saving and deleted.

Usage:  python tests/live/live_legend.py VERIFICATION_DIR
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

SOURCE, WORK = "luminaire-containers.dwg", "live-legend-work.dwg"
BLOCKS = ["392 - LIGHT", "spot light symbol"]
LAYER = "MCP-LEGEND"
TITLE = "Šviestuvų kiekiai"
DESCRIPTIONS = {"392 - light": "Įleidžiamas šviestuvas 12 W"}
HEIGHT = 250.0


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

    def totals(**arguments: object) -> dict:
        result = until_complete(cad.count_block_references, scope="model", include_nested=True, limit=100000, **arguments)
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

        def tables() -> int:
            return sum(1 for entity in space if entity.ObjectName == "AcDbTable")

        def cells(table) -> list[list[str]]:
            return [[str(table.GetText(row, column) or "") for column in range(table.Columns)] for row in range(table.Rows)]

        before = totals()
        counted = {name: before[name] for name in BLOCKS}
        print("counted before any legend:", counted, flush=True)
        same("no table in the copy to begin with", tables(), 0)

        # ---- preview without a point
        preview = until_complete(lighting.draw_block_legend, BLOCKS, title=TITLE, descriptions=DESCRIPTIONS, text_height=HEIGHT)
        same("preview quantities equal the count", preview["quantities"], dict(sorted(counted.items(), key=lambda pair: pair[0].lower())))
        same("preview total", preview["total"], sum(counted.values()))
        proposed = preview["proposed_insertion_point"]
        highest = [float(value) for value in work.GetVariable("EXTMAX")]
        print(f"  proposed point {proposed}; drawing extents reach {highest}", flush=True)
        same("the proposed point is right of the drawing, level with its top", (proposed[0] > highest[0], proposed[1]), (True, highest[1]))
        same("preview drew nothing", (tables(), LAYER in [layer.Name for layer in work.Layers]), (0, False))
        expected_rows = [
            [TITLE],
            ["Block", "Description", "Quantity"],
            ["392 - LIGHT", DESCRIPTIONS["392 - light"], str(counted["392 - LIGHT"])],
            ["spot light symbol", "", str(counted["spot light symbol"])],
            ["Total", "", str(sum(counted.values()))],
        ]
        same("preview rows", preview["rows"], expected_rows)

        # ---- refusals
        refused = lighting.draw_block_legend(BLOCKS, insertion_point=proposed, dry_run=False)
        same("refused without confirm", (refused.get("allowed"), tables()), (False, 0))

        # ---- the table without symbols
        drawn = until_complete(
            lighting.draw_block_legend,
            BLOCKS,
            insertion_point=proposed,
            title=TITLE,
            descriptions=DESCRIPTIONS,
            text_height=HEIGHT,
            dry_run=False,
            confirm=True,
        )
        same("drawn", (drawn["success"], drawn["result"]["symbol_handles"]), (True, []))
        table = work.HandleToObject(drawn["result"]["table_handle"])
        same("it is a real table on the legend layer", (table.ObjectName, str(table.Layer)), ("AcDbTable", LAYER))
        merged = [cell[0] for cell in cells(table)[:1]] + [row for row in cells(table)[1:]]
        same("cells read back with plain ZWCAD calls", [[merged[0]], *merged[1:]], expected_rows)
        same("the title spans the table", bool(table.IsMergedCell(0, table.Columns - 1)[0]), True)
        same("top left corner", [round(float(value), 6) for value in table.InsertionPoint], [round(value, 6) for value in proposed])
        same("text height in every row type", [float(table.GetTextHeight(kind)) for kind in (1, 2, 4)], [HEIGHT] * 3)
        same("column widths as previewed", [float(table.GetColumnWidth(column)) for column in range(table.Columns)], drawn["column_widths"])
        heights = [float(table.GetRowHeight(row)) for row in range(table.Rows)]
        same("no text wrapped: every row below the title keeps its height", [round(value, 6) for value in heights[1:]], [drawn["row_height"]] * (table.Rows - 1))
        same("the title row is that high or a little higher (ZWCAD's own minimum)", drawn["row_height"] <= heights[0] <= 1.2 * drawn["row_height"], True)
        same("reported size is the table's size", drawn["table_size"], {"width": float(table.Width), "height": float(table.Height)})
        same("one table, and the counts are what they were", (tables(), totals()), (1, before))

        # ---- a second table with sample symbols
        second_point = [proposed[0], proposed[1] - 3 * drawn["table_size"]["height"], 0.0]
        with_symbols = until_complete(
            lighting.draw_block_legend,
            BLOCKS,
            insertion_point=second_point,
            text_height=HEIGHT,
            include_symbols=True,
            dry_run=False,
            confirm=True,
        )
        same("quantities are still the real ones", with_symbols["quantities"], preview["quantities"])
        same("nothing failed", with_symbols["result"].get("symbols_failed", []), [])
        second = work.HandleToObject(with_symbols["result"]["table_handle"])
        same(
            "second table read back",
            cells(second)[1:],
            [
                ["Symbol", "Block", "Quantity"],
                ["", "392 - LIGHT", str(counted["392 - LIGHT"])],
                ["", "spot light symbol", str(counted["spot light symbol"])],
                ["", "Total", str(sum(counted.values()))],
            ],
        )
        samples = [work.HandleToObject(handle) for handle in with_symbols["result"]["symbol_handles"]]
        same(
            "one sample per block, on the legend layer",
            [(sample.ObjectName, str(sample.Name), str(sample.Layer)) for sample in samples],
            [("AcDbBlockReference", "392 - LIGHT", LAYER), ("AcDbBlockReference", "spot light symbol", LAYER)],
        )
        row_heights = [float(second.GetRowHeight(row)) for row in range(second.Rows)]
        width = float(second.GetColumnWidth(0))
        inside = []
        for index, sample in enumerate(samples):
            row = 2 + index
            top = second_point[1] - sum(row_heights[:row])
            low, high = sample.GetBoundingBox()
            inside.append(
                second_point[0] <= low[0] <= high[0] <= second_point[0] + width
                and top - row_heights[row] <= low[1] <= high[1] <= top
                and math.isclose((low[0] + high[0]) / 2, second_point[0] + width / 2, abs_tol=width * 0.2)
            )
        same("each sample lies inside its own cell", inside, [True, True])
        raised = dict(before)
        for name in BLOCKS:
            raised[name] += 1
        same("the samples are counted like any block", totals(), raised)
        same("with the legend layer left out the counts are what they were", totals(exclude_layers=[LAYER]), before)
        third = until_complete(lighting.draw_block_legend, BLOCKS, insertion_point=second_point)
        same("a later legend leaves its own layer out", (third["quantities"], third["excluded_references"]), (preview["quantities"], 2))
    finally:
        if work is not None:
            work.Close(False)
        for leftover in folder.glob("live-legend-work.*"):
            leftover.unlink(missing_ok=True)
        again_active = find(previous)
        if again_active is not None:
            again_active.Activate()
    print("MATCH" if not failures else f"MISMATCH ({failures})", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
