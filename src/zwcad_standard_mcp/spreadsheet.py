"""Writing schedules as .xlsx or .csv with the standard library only.

An .xlsx file is a zip archive of a few small XML files, so no spreadsheet
library is needed. Text is always stored as text: a value read from a drawing
that happens to start with ``=`` can never become a formula.
"""

from __future__ import annotations

import csv
import io
import math
import os
import re
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_HEADER = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
# Characters an XML 1.0 document cannot contain.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")
_NOT_IN_SHEET_NAME = re.compile(r"[\[\]:*?/\\]")
_SHEET_NAME_LENGTH = 31
# A spreadsheet program treats csv text starting with one of these as a formula.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)

_STYLES = (
    f'{_HEADER}<styleSheet xmlns="{_MAIN}">'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>"
)


def clean_sheet_name(name: str) -> str:
    """A name a worksheet may have: no ``[]:*?/\\``, no quotes at the ends, at most 31 characters."""
    cleaned = _NOT_XML.sub("", _NOT_IN_SHEET_NAME.sub("", str(name))).strip().strip("'").strip()
    return cleaned[:_SHEET_NAME_LENGTH].strip() or "Sheet"


def _unique_sheet_names(names: Sequence[str]) -> list[str]:
    taken: set[str] = set()
    result = []
    for name in names:
        base = clean_sheet_name(name)
        candidate, number = base, 1
        while candidate.lower() in taken:
            number += 1
            suffix = f" ({number})"
            candidate = base[: _SHEET_NAME_LENGTH - len(suffix)] + suffix
        taken.add(candidate.lower())
        result.append(candidate)
    return result


def _column_letters(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _is_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _plain(value: object) -> str:
    return _NOT_XML.sub("", str(value))


def _sheet_xml(rows: Sequence[Sequence[object]]) -> str:
    widths: dict[int, int] = {}
    body: list[str] = []
    for row_index, row in enumerate(rows, start=1):
        style = ' s="1"' if row_index == 1 else ""
        cells: list[str] = []
        for column, value in enumerate(row):
            if value is None:
                continue
            reference = f"{_column_letters(column)}{row_index}"
            if _is_number(value):
                shown = repr(value)
                cells.append(f'<c r="{reference}"{style}><v>{shown}</v></c>')
            else:
                shown = _plain(value)
                if not shown:
                    continue
                cells.append(
                    f'<c r="{reference}"{style} t="inlineStr"><is><t xml:space="preserve">{escape(shown)}</t></is></c>'
                )
            longest = max(len(line) for line in shown.split("\n"))
            widths[column] = max(widths.get(column, 0), longest)
        body.append(f'<row r="{row_index}">{"".join(cells)}</row>')
    columns = "".join(
        f'<col min="{column + 1}" max="{column + 1}" width="{min(60, max(8, width + 2))}" customWidth="1"/>'
        for column, width in sorted(widths.items())
    )
    return (
        f'{_HEADER}<worksheet xmlns="{_MAIN}">'
        + (f"<cols>{columns}</cols>" if columns else "")
        + f'<sheetData>{"".join(body)}</sheetData></worksheet>'
    )


def _replace_file(path: Path, data: bytes) -> None:
    """Write through a temporary neighbour so a failure never leaves half a file behind."""
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_xlsx(path: Path, sheets: Mapping[str, Sequence[Sequence[object]]]) -> None:
    """Write a workbook: one worksheet per entry, first row bold.

    Numbers become numeric cells; everything else is stored as plain text.
    """
    if not sheets:
        raise ValueError("a workbook needs at least one sheet")
    names = _unique_sheet_names(list(sheets))
    parts: dict[str, str] = {}
    sheet_entries, relations, overrides = [], [], []
    for number, (name, rows) in enumerate(zip(names, sheets.values()), start=1):
        parts[f"xl/worksheets/sheet{number}.xml"] = _sheet_xml(rows)
        sheet_entries.append(f'<sheet name={quoteattr(name)} sheetId="{number}" r:id="rId{number}"/>')
        relations.append(
            f'<Relationship Id="rId{number}" Type="{_RELATIONSHIPS}/worksheet" Target="worksheets/sheet{number}.xml"/>'
        )
        overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{number}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
    relations.append(
        f'<Relationship Id="rId{len(names) + 1}" Type="{_RELATIONSHIPS}/styles" Target="styles.xml"/>'
    )
    parts["[Content_Types].xml"] = (
        f'{_HEADER}<Types xmlns="{_CONTENT_TYPES}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        f'{"".join(overrides)}</Types>'
    )
    parts["_rels/.rels"] = (
        f'{_HEADER}<Relationships xmlns="{_PACKAGE_RELATIONSHIPS}">'
        f'<Relationship Id="rId1" Type="{_RELATIONSHIPS}/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    parts["xl/workbook.xml"] = (
        f'{_HEADER}<workbook xmlns="{_MAIN}" xmlns:r="{_RELATIONSHIPS}">'
        f'<sheets>{"".join(sheet_entries)}</sheets></workbook>'
    )
    parts["xl/_rels/workbook.xml.rels"] = (
        f'{_HEADER}<Relationships xmlns="{_PACKAGE_RELATIONSHIPS}">{"".join(relations)}</Relationships>'
    )
    parts["xl/styles.xml"] = _STYLES

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        # The content types part comes first, as spreadsheet programs expect.
        for name in sorted(parts, key=lambda part: (part != "[Content_Types].xml", part)):
            archive.writestr(zipfile.ZipInfo(name, _ZIP_DATE), parts[name].encode("utf-8"), zipfile.ZIP_DEFLATED)
    _replace_file(Path(path), buffer.getvalue())


def write_csv(path: Path, rows: Sequence[Sequence[object]], delimiter: str = ";") -> None:
    """Write rows as UTF-8 text with a byte order mark, which Excel needs to read the letters right.

    Text that a spreadsheet program would run as a formula gets a leading
    apostrophe; numbers are written as they are.
    """
    if delimiter not in {";", ","}:
        raise ValueError("delimiter must be ';' or ','")
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    for row in rows:
        cells = []
        for value in row:
            if value is None:
                cells.append("")
            elif _is_number(value):
                cells.append(repr(value))
            else:
                text = _plain(value)
                cells.append("'" + text if text.startswith(_FORMULA_START) else text)
        writer.writerow(cells)
    _replace_file(Path(path), b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8"))
