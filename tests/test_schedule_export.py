"""export_block_schedule on the fake adapter: rows, refusals, and the file read back."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from test_lighting_service import build
from test_spreadsheet import read_xlsx, values

from zwcad_standard_mcp.errors import PathNotAllowedError, ValidationError
from zwcad_standard_mcp.placements import Definition, Reference, expand_placements, pattern_matcher


def service_in(folder: Path):
    return build(allowed_dirs=(str(folder),))


# --- attributes travel with each placement --------------------------------------------


def test_attributes_of_a_reference_travel_with_its_placement() -> None:
    top = [Reference(handle="T", name="ROOM", layer="0"), Reference(handle="D", name="LUM", layer="0", attributes=(("TYPE", "A1"),))]
    definitions = {"ROOM": Definition(name="ROOM", references=(Reference(handle="n", name="LUM", layer="0", attributes=(("TYPE", "A2"),)),))}
    placements, _ = expand_placements(top, definitions, pattern_matcher(["LUM"]))
    assert {placement.key: placement.attributes for placement in placements} == {
        "D": (("TYPE", "A1"),),
        "T/n": (("TYPE", "A2"),),
    }


# --- preview -------------------------------------------------------------------------


def test_preview_lists_one_row_per_block_with_direct_nested_and_total(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    target = tmp_path / "schedule.xlsx"
    result = service.export_block_schedule(["LUM-*"], str(target))
    assert result["success"] is True and result["dry_run"] is True and result["complete"] is True
    assert result["columns"] == ["Block", "Direct", "Nested", "Total"]
    assert result["rows"] == [["LUM-A", 3, 2, 5], ["LUM-B", 1, 2, 3]]
    assert result["totals"] == ["Total", 4, 4, 8]
    assert result["file_path"] == str(target) and result["format"] == "xlsx"
    assert not target.exists()


def test_descriptions_become_a_column(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    result = service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"), descriptions={"lum-a": "Downlight"})
    assert result["columns"] == ["Block", "Description", "Direct", "Nested", "Total"]
    assert result["rows"] == [["LUM-A", "Downlight", 3, 2, 5], ["LUM-B", "", 1, 2, 3]]
    assert result["totals"] == ["Total", "", 4, 4, 8]


def test_by_layer_adds_a_column_per_layer_the_symbols_are_shown_on(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    result = service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"), by_layer=True)
    assert result["columns"] == ["Block", "Direct", "Nested", "Total", "Layer: LIGHT", "Layer: ROOMS"]
    assert result["rows"] == [["LUM-A", 3, 2, 5, 3, 2], ["LUM-B", 1, 2, 3, 3, 0]]
    assert result["totals"] == ["Total", 4, 4, 8, 6, 2]


def test_area_layer_adds_a_column_per_outline_and_one_for_the_rest(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    result = service.export_block_schedule(
        ["LUM-*"], str(tmp_path / "s.xlsx"), area_layer="ZONES", label_layer="ROOM-NO"
    )
    assert result["columns"] == ["Block", "Direct", "Nested", "Total", "Area: 101", "Area: 102", "Area: unassigned"]
    assert result["rows"] == [["LUM-A", 3, 2, 5, 2, 1, 2], ["LUM-B", 1, 2, 3, 1, 1, 1]]
    assert result["totals"] == ["Total", 4, 4, 8, 3, 2, 3]


def test_outlines_without_a_single_label_are_named_by_handle(tmp_path) -> None:
    service, adapter = service_in(tmp_path)
    adapter.labels.append({"handle": "T9", "layer": "ROOM-NO", "kind": "text", "text": "101", "position": [24.5, 4.5, 0.0]})
    result = service.export_block_schedule(
        ["LUM-*"], str(tmp_path / "s.xlsx"), area_layer="ZONES", label_layer="ROOM-NO"
    )
    # Z2 now holds two labels, so it is not named by either.
    assert result["columns"][4:] == ["Area: 101", "Area: Z2", "Area: unassigned"]


def test_two_outlines_with_the_same_label_stay_separate_columns(tmp_path) -> None:
    service, adapter = service_in(tmp_path)
    adapter.labels[1]["text"] = "101"
    result = service.export_block_schedule(
        ["LUM-*"], str(tmp_path / "s.xlsx"), area_layer="ZONES", label_layer="ROOM-NO"
    )
    assert result["columns"][4:] == ["Area: 101 (Z1)", "Area: 101 (Z2)", "Area: unassigned"]


def test_split_by_attributes_gives_a_row_per_value(tmp_path) -> None:
    service, adapter = service_in(tmp_path)
    for handle, code in (("L1", "A1"), ("L2", "A1"), ("L4", "A2")):
        adapter.entities[handle]["attributes"] = [{"tag": "type", "text": code, "handle": "", "constant": False}]
    adapter.block_contents["ROOM"][0]["attributes"] = {"TYPE": "A2"}
    result = service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"), split_by_attributes=["type"])
    assert result["columns"] == ["Block", "TYPE", "Direct", "Nested", "Total"]
    assert result["rows"] == [
        ["LUM-A", "A1", 2, 0, 2],
        ["LUM-A", "A2", 1, 2, 3],
        ["LUM-B", "", 1, 2, 3],
    ]
    assert result["totals"] == ["Total", "", 4, 4, 8]


def test_attributes_are_not_read_unless_asked_for(tmp_path) -> None:
    service, adapter = service_in(tmp_path)
    asked = []
    original = adapter.block_placement_sources

    def spy(scope, name_patterns, with_attributes=False):
        asked.append(with_attributes)
        return original(scope, name_patterns, with_attributes)

    adapter.block_placement_sources = spy
    service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"))
    service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"), split_by_attributes=["TYPE"])
    assert asked == [False, True]


def test_exclude_layers_leaves_symbols_out_and_says_how_many(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    result = service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"), exclude_layers=["ROOMS"])
    assert result["rows"] == [["LUM-A", 3, 0, 3], ["LUM-B", 1, 2, 3]]
    assert result["excluded_references"] == 2
    assert any("2" in line and "left out" in line for line in result["notes"])


def test_symbols_inside_an_external_reference_get_their_own_column(tmp_path) -> None:
    service, adapter = service_in(tmp_path)
    adapter.block_definitions[2]["is_xref"] = True
    result = service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"))
    assert result["columns"] == ["Block", "Direct", "Nested", "Total", "In xref"]
    assert result["rows"] == [["LUM-A", 3, 2, 5, 2], ["LUM-B", 1, 2, 3, 2]]


def test_no_matching_block_gives_an_empty_schedule_with_zero_totals(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    result = service.export_block_schedule(["NOTHING*"], str(tmp_path / "s.xlsx"))
    assert result["rows"] == [] and result["totals"] == ["Total", 0, 0, 0]


def test_notes_name_the_drawing_and_say_the_count_is_complete(tmp_path) -> None:
    service, adapter = service_in(tmp_path)
    result = service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"))
    text = " | ".join(result["notes"])
    assert str(adapter.get_current_document()["name"]) in text
    assert "complete" in text.lower()
    assert "LUM-*" in text


# --- refusals ------------------------------------------------------------------------


def test_a_path_outside_the_allowed_folders_is_refused(tmp_path) -> None:
    service, _ = service_in(tmp_path / "allowed")
    with pytest.raises(PathNotAllowedError):
        service.export_block_schedule(["LUM-*"], str(tmp_path / "elsewhere" / "s.xlsx"))


def test_without_allowed_folders_nothing_can_be_exported(tmp_path) -> None:
    service, _ = build()
    with pytest.raises(PathNotAllowedError):
        service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"))


@pytest.mark.parametrize("name", ["schedule.txt", "schedule.dwg", "schedule", "schedule.xlsm"])
def test_only_xlsx_and_csv_files_are_written(tmp_path, name) -> None:
    service, _ = service_in(tmp_path)
    with pytest.raises(ValidationError):
        service.export_block_schedule(["LUM-*"], str(tmp_path / name))


def test_the_folder_must_exist(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    with pytest.raises(ValidationError):
        service.export_block_schedule(["LUM-*"], str(tmp_path / "missing" / "s.xlsx"))


def test_block_names_are_required(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    with pytest.raises(ValidationError):
        service.export_block_schedule([" "], str(tmp_path / "s.xlsx"))


def test_writing_needs_confirmation(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    target = tmp_path / "s.xlsx"
    result = service.export_block_schedule(["LUM-*"], str(target), dry_run=False)
    assert result.get("allowed") is False and result.get("requires_confirmation") is True
    assert not target.exists()


def test_an_existing_file_is_kept_unless_overwrite_is_set(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    target = tmp_path / "s.csv"
    target.write_text("keep me", encoding="utf-8")
    preview = service.export_block_schedule(["LUM-*"], str(target))
    assert preview["file_exists"] is True
    with pytest.raises(ValidationError):
        service.export_block_schedule(["LUM-*"], str(target), dry_run=False, confirm=True)
    assert target.read_text(encoding="utf-8") == "keep me"
    written = service.export_block_schedule(["LUM-*"], str(target), overwrite=True, dry_run=False, confirm=True)
    assert written["success"] is True and target.read_bytes().startswith(b"\xef\xbb\xbf")


def test_an_unfinished_read_of_the_drawing_writes_nothing(tmp_path) -> None:
    service, adapter = service_in(tmp_path)
    adapter.block_placement_sources = lambda scope, patterns, with_attributes=False: {
        "top": [],
        "definitions": {},
        "complete": False,
        "definitions_scanned": 3,
    }
    target = tmp_path / "s.xlsx"
    preview = service.export_block_schedule(["LUM-*"], str(target))
    assert preview["complete"] is False and "rows" not in preview
    result = service.export_block_schedule(["LUM-*"], str(target), dry_run=False, confirm=True)
    assert result["success"] is False and result["complete"] is False
    assert not target.exists()


# --- the written file ----------------------------------------------------------------


def test_written_workbook_equals_the_preview_and_needs_no_write_switch(tmp_path) -> None:
    service, _ = service_in(tmp_path)  # the drawing write switch is off
    target = tmp_path / "schedule.xlsx"
    arguments = dict(by_layer=True, descriptions={"LUM-A": "Kambarių šviestuvas <LED> & co"})
    preview = service.export_block_schedule(["LUM-*"], str(target), **arguments)
    written = service.export_block_schedule(["LUM-*"], str(target), dry_run=False, confirm=True, **arguments)
    assert written["success"] is True and written["dry_run"] is False
    assert written["rows_written"] == 2 and written["size_bytes"] == target.stat().st_size
    sheets = read_xlsx(target)
    assert list(sheets) == ["Schedule"]
    rows = values(sheets["Schedule"])
    expected = [preview["columns"], *preview["rows"], preview["totals"]]
    assert rows[: len(expected)] == [[float(cell) if isinstance(cell, int) else cell or None for cell in row] for row in expected]
    assert rows[len(expected)] == []  # an empty row, then the notes
    assert [row[0] for row in rows[len(expected) + 1 :]] == written["notes"]


def test_written_csv_equals_the_preview(tmp_path) -> None:
    service, _ = service_in(tmp_path)
    target = tmp_path / "schedule.csv"
    preview = service.export_block_schedule(["LUM-*"], str(target), delimiter=",")
    written = service.export_block_schedule(["LUM-*"], str(target), delimiter=",", dry_run=False, confirm=True)
    rows = list(csv.reader(io.StringIO(target.read_bytes().decode("utf-8-sig")), delimiter=","))
    expected = [preview["columns"], *preview["rows"], preview["totals"]]
    assert rows[: len(expected)] == [[str(cell) for cell in row] for row in expected]
    assert [row[0] for row in rows[len(expected) + 1 :]] == written["notes"]


def test_a_file_that_cannot_be_written_is_reported_plainly(tmp_path, monkeypatch) -> None:
    service, _ = service_in(tmp_path)

    def locked(path, sheets):
        raise PermissionError("in use")

    monkeypatch.setattr("zwcad_standard_mcp.services.lighting_service.write_xlsx", locked)
    with pytest.raises(ValidationError, match="open in another program"):
        service.export_block_schedule(["LUM-*"], str(tmp_path / "s.xlsx"), dry_run=False, confirm=True)
