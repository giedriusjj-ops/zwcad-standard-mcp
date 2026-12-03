"""Live check: the schedule file equals the counts, and attributes split the rows.

Needs ZWCAD running with VERIFICATION_DIR/luminaire-containers.dwg available.
Part 1 writes a schedule of that drawing (.xlsx and .csv) into VERIFICATION_DIR,
reads both files back without the writer's code and compares every row with
count_block_references. When Excel is installed the workbook is also opened in
Excel itself, read-only, to prove it is a file Excel accepts.
Part 2 makes a new unsaved drawing with a block that has attributes, placed
directly and inside another block, and checks the rows split by attribute.
No drawing is saved; the written files are deleted afterwards.

Usage:  python tests/live/live_schedule.py VERIFICATION_DIR
"""

from __future__ import annotations

import csv
import io
import posixpath
import re
import sys
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pythoncom
import win32com.client

from zwcad_standard_mcp.adapters.factory import build_adapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.services import CadService, LightingService

COPY = "luminaire-containers.dwg"
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def doubles(*values: float):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(float(value) for value in values))


def read_workbook(path: Path) -> list[list]:
    """First sheet as rows of values, read with zipfile and an XML parser only."""
    with zipfile.ZipFile(path) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        targets = {
            item.get("Id"): item.get("Target")
            for item in ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels")).iter(f"{PACKAGE}Relationship")
        }
        sheet = next(workbook.iter(f"{MAIN}sheet"))
        root = ElementTree.fromstring(archive.read(posixpath.join("xl", targets[sheet.get(f"{RELATION}id")])))
    rows = []
    for row in root.iter(f"{MAIN}row"):
        cells: list = []
        for cell in row.iter(f"{MAIN}c"):
            letters = re.match(r"[A-Z]+", cell.get("r")).group(0)
            column = 0
            for letter in letters:
                column = column * 26 + ord(letter) - 64
            while len(cells) < column - 1:
                cells.append(None)
            if cell.get("t") == "inlineStr":
                cells.append("".join(node.text or "" for node in cell.iter(f"{MAIN}t")))
            else:
                number = float(cell.find(f"{MAIN}v").text)
                cells.append(int(number) if number.is_integer() else number)
        rows.append(cells)
    return rows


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
        print(f"  {'ok   ' if ok else 'WRONG'} {what}" + ("" if ok else f": {found!r} (expected {expected!r})"), flush=True)

    def find(name: str):
        for index in range(app.Documents.Count):
            if app.Documents.Item(index).Name == name:
                return app.Documents.Item(index)
        return None

    def until_complete(call, **arguments: object) -> dict:
        for _attempt in range(30):
            result = call(**arguments)
            if not result.get("success", True) and result.get("complete", True):
                raise SystemExit(f"{call.__name__} failed: {result}")
            if result.get("complete", True) and result.get("nested_complete", True):
                return result
        raise SystemExit(f"{call.__name__}: not complete after 30 calls")

    previous = app.ActiveDocument.Name
    workbook_path, csv_path = folder / "live-schedule.xlsx", folder / "live-schedule.csv"
    fixture = None
    try:
        # ---- part 1: the file equals the counts
        document = find(COPY) or app.Documents.Open(str(folder / COPY))
        document.Activate()
        for _wait in range(50):  # switching drawings takes ZWCAD a moment
            if app.ActiveDocument.Name == COPY:
                break
            time.sleep(0.1)
        else:
            raise SystemExit(f"active document is {app.ActiveDocument.Name}, expected {COPY}")
        print("drawing:", app.ActiveDocument.Name, flush=True)
        counted = until_complete(
            cad.count_block_references, scope="model", include_nested=True, by_layer=True, limit=100000
        )
        by_count = {row["block_name"]: row for row in counted["data"]}
        preview = until_complete(lighting.export_block_schedule, name_patterns=["*"], file_path=str(workbook_path), by_layer=True)
        same("preview writes nothing", workbook_path.exists(), False)
        layers = [heading[len("Layer: ") :] for heading in preview["columns"][4:]]
        expected_rows = sorted(
            (
                [name, row["count"], row["nested_count"], row["total_count"], *[row["layers"].get(layer, 0) for layer in layers]]
                for name, row in by_count.items()
            ),
            key=lambda row: row[0].lower(),
        )
        same(f"preview rows equal count_block_references ({len(expected_rows)} blocks)", preview["rows"], expected_rows)
        same("totals row", preview["totals"][1:4], [sum(row[index] for row in expected_rows) for index in (1, 2, 3)])
        same("every layer of the count has a column", sorted(layers), sorted({layer for row in by_count.values() for layer in row["layers"]}))

        written = until_complete(
            lighting.export_block_schedule,
            name_patterns=["*"],
            file_path=str(workbook_path),
            by_layer=True,
            overwrite=True,
            dry_run=False,
            confirm=True,
        )
        table = [preview["columns"], *expected_rows, preview["totals"]]
        same("workbook rows read back equal the counts", read_workbook(workbook_path)[: len(table)], table)
        same("notes follow after an empty row", [row[0] for row in read_workbook(workbook_path)[len(table) + 1 :]], written["notes"])
        print("  notes:", written["notes"], flush=True)

        until_complete(
            lighting.export_block_schedule, name_patterns=["*"], file_path=str(csv_path), by_layer=True, overwrite=True, dry_run=False, confirm=True
        )
        raw = csv_path.read_bytes()
        same("csv starts with the UTF-8 mark", raw[:3], b"\xef\xbb\xbf")
        lines = list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
        same("csv rows read back equal the counts", lines[: len(table)], [[str(cell) for cell in row] for row in table])

        try:
            excel = win32com.client.DispatchEx("Excel.Application")
        except Exception as exc:  # Excel is optional
            excel = None
            print(f"  (Excel check skipped: {exc})", flush=True)
        if excel is not None:
            try:
                excel.Visible = False
                excel.DisplayAlerts = False
                book = excel.Workbooks.Open(str(workbook_path), 0, True)
                sheet = book.Worksheets(1)
                cells = sheet.UsedRange.Value
                seen = [
                    [int(cell) if isinstance(cell, float) and cell.is_integer() else cell for cell in row]
                    for row in cells[: len(table)]
                ]
                same("Excel opens the workbook and shows the same cells", seen, [list(row) for row in table])
                same("Excel sheet name", sheet.Name, "Schedule")
                same("Excel shows the header in bold", bool(sheet.Cells(1, 1).Font.Bold), True)
                same("Excel shows quantities as numbers", isinstance(cells[1][1], float), True)
                book.Close(False)
            finally:
                excel.Quit()

        # ---- part 2: rows split by attribute values
        print("attributes", flush=True)
        fixture = app.Documents.Add()
        fixture.Activate()
        space = fixture.ModelSpace
        symbol = fixture.Blocks.Add(doubles(0, 0, 0), "MCP-TEST-ATT")
        symbol.AddCircle(doubles(0, 0, 0), 50.0)
        symbol.AddAttribute(100.0, 0, "Type", doubles(0, 100, 0), "TYPE", "A1")
        symbol.AddAttribute(100.0, 2, "Maker", doubles(0, 250, 0), "MAKER", "ACME")  # 2 = constant
        box = fixture.Blocks.Add(doubles(0, 0, 0), "MCP-TEST-BOX")
        inner = box.InsertBlock(doubles(500, 500, 0), "MCP-TEST-ATT", 1.0, 1.0, 1.0, 0.0)

        def set_type(reference, value: str) -> None:
            for attribute in reference.GetAttributes():
                if attribute.TagString == "TYPE":
                    attribute.TextString = value

        set_type(inner, "C3")
        for index, value in enumerate(("A1", "A1", "B2")):
            set_type(space.InsertBlock(doubles(1000 * index, 0, 0), "MCP-TEST-ATT", 1.0, 1.0, 1.0, 0.0), value)
        for index in range(2):
            space.InsertBlock(doubles(1000 * index, 5000, 0), "MCP-TEST-BOX", 1.0, 1.0, 1.0, 0.0)
        split = until_complete(
            lighting.export_block_schedule,
            name_patterns=["MCP-TEST-ATT"],
            file_path=str(workbook_path),
            split_by_attributes=["type", "maker"],
        )
        same("columns", split["columns"], ["Block", "TYPE", "MAKER", "Direct", "Nested", "Total"])
        same(
            "rows per attribute value, constant attribute included",
            split["rows"],
            [
                ["MCP-TEST-ATT", "A1", "ACME", 2, 0, 2],
                ["MCP-TEST-ATT", "B2", "ACME", 1, 0, 1],
                ["MCP-TEST-ATT", "C3", "ACME", 0, 2, 2],
            ],
        )
        plain = until_complete(lighting.export_block_schedule, name_patterns=["MCP-TEST-ATT"], file_path=str(workbook_path))
        same("without the split it is one row", plain["rows"], [["MCP-TEST-ATT", 3, 2, 5]])
    finally:
        if fixture is not None:
            fixture.Close(False)
        for path in (workbook_path, csv_path):
            path.unlink(missing_ok=True)
        again = find(previous)
        if again is not None:
            again.Activate()
    print("MATCH" if not failures else f"MISMATCH ({failures})", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
