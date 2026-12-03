"""Writing .xlsx and .csv files with the standard library only."""

from __future__ import annotations

import csv
import io
import posixpath
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest

from zwcad_standard_mcp.spreadsheet import clean_sheet_name, write_csv, write_xlsx

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def column_index(reference: str) -> int:
    letters = re.match(r"[A-Z]+", reference).group(0)
    index = 0
    for letter in letters:
        index = index * 26 + ord(letter) - 64
    return index - 1


def read_xlsx(path: Path) -> dict[str, list[list]]:
    """Read a workbook back independently of the writer: sheet name -> rows of (kind, value, style)."""
    with zipfile.ZipFile(path) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        targets = {
            item.get("Id"): item.get("Target")
            for item in ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels")).iter(f"{PACKAGE}Relationship")
        }
        sheets: dict[str, list[list]] = {}
        for sheet in workbook.iter(f"{MAIN}sheet"):
            part = posixpath.join("xl", targets[sheet.get(f"{RELATION}id")])
            rows = []
            for row in ElementTree.fromstring(archive.read(part)).iter(f"{MAIN}row"):
                cells: list = []
                for cell in row.iter(f"{MAIN}c"):
                    position = column_index(cell.get("r"))
                    while len(cells) < position:
                        cells.append(None)
                    if cell.get("t") == "inlineStr":
                        value = ("text", "".join(node.text or "" for node in cell.iter(f"{MAIN}t")), cell.get("s"))
                    else:
                        assert cell.find(f"{MAIN}f") is None, "no cell may be a formula"
                        value = ("number", float(cell.find(f"{MAIN}v").text), cell.get("s"))
                    cells.append(value)
                rows.append(cells)
            sheets[sheet.get("name")] = rows
    return sheets


def values(rows: list[list]) -> list[list]:
    return [[None if cell is None else cell[1] for cell in row] for row in rows]


def test_workbook_is_a_zip_whose_parts_are_all_valid_xml(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"Schedule": [["Block", "Total"], ["392 - LIGHT", 953]]})
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        assert {
            "[Content_Types].xml",
            "_rels/.rels",
            "xl/workbook.xml",
            "xl/_rels/workbook.xml.rels",
            "xl/styles.xml",
            "xl/worksheets/sheet1.xml",
        } <= names
        for name in names:
            ElementTree.fromstring(archive.read(name))


def test_values_read_back_as_written_including_special_characters(tmp_path):
    path = tmp_path / "schedule.xlsx"
    rows = [
        ["Block", "Description", "Total"],
        ["Kambarių šviestuvai", '<&>" and \'quotes\'', 12],
        ["  leading and trailing spaces  ", "two\nlines", 0.5],
    ]
    write_xlsx(path, {"Schedule": rows})
    assert values(read_xlsx(path)["Schedule"]) == rows


def test_numbers_are_numeric_cells_and_text_is_text(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"S": [["Name", "Count"], ["A", 7], ["12", 2.25]]})
    rows = read_xlsx(path)["S"]
    assert [cell[0] for cell in rows[1]] == ["text", "number"]
    assert [cell[0] for cell in rows[2]] == ["text", "number"]  # the text "12" stays text


def test_text_that_looks_like_a_formula_is_stored_as_plain_text(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"S": [["Name"], ['=HYPERLINK("http://example.invalid","x")'], ["+1"], ["@SUM(A1)"]]})
    rows = read_xlsx(path)["S"]  # read_xlsx asserts that no cell holds a formula
    assert [row[0][0] for row in rows] == ["text", "text", "text", "text"]
    assert rows[1][0][1] == '=HYPERLINK("http://example.invalid","x")'


def test_first_row_is_bold_and_other_rows_are_not(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"S": [["Name", "Count"], ["A", 7]]})
    rows = read_xlsx(path)["S"]
    assert {cell[2] for cell in rows[0]} == {"1"}
    assert {cell[2] for cell in rows[1]} <= {None, "0"}
    with zipfile.ZipFile(path) as archive:
        styles = ElementTree.fromstring(archive.read("xl/styles.xml"))
    fonts = list(styles.find(f"{MAIN}fonts"))
    formats = list(styles.find(f"{MAIN}cellXfs"))
    assert fonts[int(formats[1].get("fontId"))].find(f"{MAIN}b") is not None
    assert fonts[int(formats[0].get("fontId"))].find(f"{MAIN}b") is None


def test_empty_cells_are_left_out_and_columns_stay_in_place(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"S": [["A", "B", "C"], ["x", None, 3], [None, "", None]]})
    assert values(read_xlsx(path)["S"]) == [["A", "B", "C"], ["x", None, 3.0], []]


def test_characters_that_xml_cannot_hold_are_dropped(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"S": [["a\x00b\x07c\x1fd"]]})
    assert values(read_xlsx(path)["S"]) == [["abcd"]]


def test_several_sheets_keep_their_order_and_names(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"Schedule": [["a"]], "Per area": [["b"]], "Notes": [["c"]]})
    assert list(read_xlsx(path)) == ["Schedule", "Per area", "Notes"]


def test_sheet_names_are_made_valid(tmp_path):
    assert clean_sheet_name("Rooms [1]: a/b\\c*?") == "Rooms 1 abc"
    assert clean_sheet_name("x" * 40) == "x" * 31
    assert clean_sheet_name("  ") == "Sheet"
    assert clean_sheet_name("'quoted'") == "quoted"
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"a/b": [["1"]], "a:b": [["2"]]})
    assert list(read_xlsx(path)) == ["ab", "ab (2)"]


def test_a_workbook_needs_at_least_one_sheet(tmp_path):
    with pytest.raises(ValueError):
        write_xlsx(tmp_path / "empty.xlsx", {})


def test_numbers_that_are_not_finite_are_written_as_text(tmp_path):
    path = tmp_path / "schedule.xlsx"
    write_xlsx(path, {"S": [[float("nan"), float("inf"), True]]})
    assert [cell[0] for cell in read_xlsx(path)["S"][0]] == ["text", "text", "text"]


def test_csv_starts_with_the_utf8_mark_and_uses_the_separator(tmp_path):
    path = tmp_path / "schedule.csv"
    write_csv(path, [["Block", "Total"], ["Kambarių šviestuvai; LED", 12], ["x", None]])
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert text.splitlines()[0] == "Block;Total"
    assert list(csv.reader(io.StringIO(text), delimiter=";")) == [
        ["Block", "Total"],
        ["Kambarių šviestuvai; LED", "12"],
        ["x", ""],
    ]


def test_csv_with_comma_separator(tmp_path):
    path = tmp_path / "schedule.csv"
    write_csv(path, [["a", "b"], ["1,5", 2]], delimiter=",")
    assert path.read_bytes().decode("utf-8-sig").splitlines() == ["a,b", '"1,5",2']


def test_csv_separator_must_be_semicolon_or_comma(tmp_path):
    with pytest.raises(ValueError):
        write_csv(tmp_path / "x.csv", [["a"]], delimiter="|")


def test_csv_text_that_a_spreadsheet_would_run_as_a_formula_is_made_harmless(tmp_path):
    path = tmp_path / "schedule.csv"
    write_csv(path, [["=1+1"], ["+cmd"], ["-2+3"], ["@SUM(A1)"], ["\tx"], [-5], ["plain - text"]])
    rows = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig")), delimiter=";"))
    assert rows == [["'=1+1"], ["'+cmd"], ["'-2+3"], ["'@SUM(A1)"], ["'\tx"], ["-5"], ["plain - text"]]


def test_a_failed_write_leaves_no_half_written_file(tmp_path):
    path = tmp_path / "schedule.xlsx"

    class Unwritable:
        def __str__(self) -> str:
            raise RuntimeError("cannot be written")

    with pytest.raises(RuntimeError):
        write_xlsx(path, {"S": [["ok"], [Unwritable()]]})
    assert list(tmp_path.iterdir()) == []
