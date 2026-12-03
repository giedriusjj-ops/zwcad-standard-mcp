"""compare_block_placements on the fake adapter: two open drawings, one result."""

from __future__ import annotations

import copy

import pytest
from test_lighting_service import build, reference
from test_spreadsheet import read_xlsx, values

from zwcad_standard_mcp.errors import PathNotAllowedError, ValidationError

OLD, NEW = "sample.dwg", "rev-b.dwg"


def two(*, allowed_dirs: tuple[str, ...] = ()):
    """The standard drawing twice: open as sample.dwg (active) and as rev-b.dwg."""
    service, older = build(allowed_dirs=allowed_dirs)
    _, newer = build()
    newer.document.update(name=NEW, full_name=f"C:/drawings/{NEW}")
    older._documents.append(newer.document)
    older.revisions[NEW] = newer
    return service, older, newer


def edited():
    """rev-b: one luminaire added, L3 removed, L4 moved by 5, room R1 moved by 100."""
    service, older, newer = two()
    newer.entities["N1"] = reference("N1", "LUM-A", "LIGHT", (70, 70))
    del newer.entities["L3"]
    newer.entities["L4"]["insertion_point"] = [55.0, 50.0, 0.0]
    newer.entities["R1"]["insertion_point"] = [120.0, 0.0, 0.0]
    return service, older, newer


def row(result: dict, block: str) -> tuple[int, ...]:
    found = next(item for item in result["summary"] if item["block_name"] == block)
    return tuple(found[key] for key in ("before", "after", "unchanged", "added", "removed", "moved", "changed"))


def test_two_equal_drawings_are_identical() -> None:
    service, _, _ = two()
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"])
    assert result["success"] is True and result["complete"] is True and result["identical"] is True
    assert row(result, "LUM-A") == (5, 5, 5, 0, 0, 0, 0) and row(result, "LUM-B") == (3, 3, 3, 0, 0, 0, 0)
    assert result["totals"]["unchanged"] == 8
    assert result["before"] == {"document": OLD, "symbols": 8} and result["after"] == {"document": NEW, "symbols": 8}
    assert all(result[key] == [] for key in ("added", "removed", "moved", "changed", "containers_moved"))


def test_known_edits_are_reported_exactly() -> None:
    service, _, _ = edited()
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"])
    assert result["identical"] is False
    assert row(result, "LUM-A") == (5, 6, 3, 1, 0, 2, 0)
    assert row(result, "LUM-B") == (3, 2, 1, 0, 1, 1, 0)
    assert [(item["block_name"], item["position"]) for item in result["added"]] == [("LUM-A", [70.0, 70.0, 0.0])]
    assert [(item["block_name"], item["path"]) for item in result["removed"]] == [("LUM-B", "L3")]
    assert sorted((item["path"], item["distance"]) for item in result["moved"]) == [("L4", 5.0), ("R1/r1", 100.0), ("R1/r2", 100.0)]
    assert result["containers_moved"] == [
        {"container": "ROOM", "handle": "R1", "vector": [100.0, 0.0], "distance": 100.0, "symbols": 2, "by_block": {"LUM-A": 1, "LUM-B": 1}}
    ]


def test_a_symbol_moved_inside_the_room_block_is_not_a_moved_room() -> None:
    service, _, newer = two()
    newer.block_contents["ROOM"][0]["insertion_point"] = [1.0, 2.5, 0.0]
    result = service.compare_block_placements(OLD, NEW, ["LUM-A"])
    assert row(result, "LUM-A") == (5, 5, 3, 0, 0, 2, 0)
    assert result["containers_moved"] == []


def test_neither_drawing_is_changed_and_the_active_one_stays_active() -> None:
    service, older, newer = edited()
    snapshots = [copy.deepcopy((adapter.entities, adapter.block_contents, adapter.layers)) for adapter in (older, newer)]
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"])
    assert [(adapter.entities, adapter.block_contents, adapter.layers) for adapter in (older, newer)] == snapshots
    assert result["active_document"] == OLD and older.get_current_document()["name"] == OLD


def test_the_order_of_the_two_drawings_matters() -> None:
    service, _, _ = edited()
    result = service.compare_block_placements(NEW, OLD, ["LUM-*"])
    assert row(result, "LUM-A") == (6, 5, 3, 0, 1, 2, 0) and row(result, "LUM-B") == (2, 3, 1, 1, 0, 1, 0)


def test_a_shifted_revision_needs_the_offset() -> None:
    service, _, newer = two()
    for entity in newer.entities.values():
        entity["insertion_point"] = [entity["insertion_point"][0] + 1000.0, entity["insertion_point"][1] - 200.0, 0.0]
    assert service.compare_block_placements(OLD, NEW, ["LUM-*"], offset=[1000.0, -200.0])["identical"] is True
    assert service.compare_block_placements(OLD, NEW, ["LUM-*"])["totals"]["moved"] == 8


def test_without_handles_moves_become_removed_plus_added() -> None:
    service, _, _ = edited()
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"], use_handles=False)
    assert row(result, "LUM-A") == (5, 6, 3, 3, 2, 0, 0) and result["containers_moved"] == []


def test_unrelated_files_get_a_hint_about_handles() -> None:
    service, _, newer = two()
    for handle in list(newer.entities):
        entity = newer.entities.pop(handle)
        entity["handle"] = "Q" + handle
        entity["insertion_point"] = [entity["insertion_point"][0] + 300.0, entity["insertion_point"][1], 0.0]
        newer.entities["Q" + handle] = entity
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"])
    assert result["totals"]["moved"] == 0 and result["totals"]["added"] == 8 and result["totals"]["removed"] == 8
    assert any("share no object" in note for note in result["notes"])


def test_tolerance_is_passed_on() -> None:
    service, _, newer = two()
    newer.entities["L1"]["insertion_point"] = [2.4, 2.0, 0.0]
    assert service.compare_block_placements(OLD, NEW, ["LUM-*"], tolerance=0.5)["identical"] is True
    assert service.compare_block_placements(OLD, NEW, ["LUM-*"], tolerance=0.1)["totals"]["moved"] == 1


def test_lists_are_cut_at_the_limit_and_the_counts_stay_exact() -> None:
    service, _, newer = two()
    for number in range(7):
        newer.entities[f"N{number}"] = reference(f"N{number}", "LUM-A", "LIGHT", (200 + number, 0))
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"], limit=3)
    assert len(result["added"]) == 3 and result["totals"]["added"] == 7
    assert result["truncated"] == {"added": 7}


def test_no_matching_block_is_an_empty_identical_result() -> None:
    service, _, _ = two()
    result = service.compare_block_placements(OLD, NEW, ["NOTHING*"])
    assert result["success"] is True and result["identical"] is True and result["summary"] == []
    assert result["totals"]["before"] == 0


@pytest.mark.parametrize(
    "arguments",
    [
        {"before": OLD, "after": NEW, "name_patterns": []},
        {"before": OLD, "after": OLD, "name_patterns": ["LUM-*"]},
        {"before": "", "after": NEW, "name_patterns": ["LUM-*"]},
        {"before": OLD, "after": "missing.dwg", "name_patterns": ["LUM-*"]},
        {"before": OLD, "after": NEW, "name_patterns": ["LUM-*"], "tolerance": -1},
        {"before": OLD, "after": NEW, "name_patterns": ["LUM-*"], "tolerance": float("nan")},
        {"before": OLD, "after": NEW, "name_patterns": ["LUM-*"], "offset": [1.0]},
        {"before": OLD, "after": NEW, "name_patterns": ["LUM-*"], "offset": ["a", "b"]},
    ],
)
def test_arguments_are_checked(arguments) -> None:
    service, _, _ = two()
    with pytest.raises(ValidationError):
        service.compare_block_placements(**arguments)


def test_a_drawing_that_is_not_open_is_named_with_the_open_ones() -> None:
    service, _, _ = two()
    with pytest.raises(ValidationError, match="rev-b.dwg"):
        service.compare_block_placements(OLD, "plan.dwg", ["LUM-*"])


def test_two_open_drawings_with_one_name_need_the_full_path() -> None:
    service, older, newer = two()
    newer.document.update(name=OLD, full_name="D:/rev-b/sample.dwg")
    older.revisions = {"D:/rev-b/sample.dwg": newer}
    with pytest.raises(ValidationError, match="full path"):
        service.compare_block_placements(OLD, OLD, ["LUM-*"])
    newer.entities["N1"] = reference("N1", "LUM-A", "LIGHT", (70, 70))
    result = service.compare_block_placements("C:/drawings/sample.dwg", "d:\\rev-b\\SAMPLE.dwg", ["LUM-*"])
    assert result["totals"]["added"] == 1
    assert result["after"]["document"] == "D:/rev-b/sample.dwg"


def test_an_unfinished_read_gives_no_numbers() -> None:
    service, _, newer = two()
    newer.block_placement_sources = lambda scope, patterns, with_attributes=False, document=None: {
        "top": [],
        "definitions": {},
        "complete": False,
        "definitions_scanned": 1,
    }
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"])
    assert result["success"] is True and result["complete"] is False
    assert "summary" not in result and "call" in result["note"].lower()


# --- optional file ----------------------------------------------------------------------


def test_the_file_is_previewed_first_and_written_only_when_confirmed(tmp_path) -> None:
    service, _, newer = two(allowed_dirs=(str(tmp_path),))
    newer.entities["N1"] = reference("N1", "LUM-A", "LIGHT", (70, 70))
    del newer.entities["L3"]
    newer.entities["L4"]["insertion_point"] = [55.0, 50.0, 0.0]
    newer.entities["R1"]["insertion_point"] = [120.0, 0.0, 0.0]
    newer.entities["L1"]["layer"] = "EMERGENCY"
    target = tmp_path / "changes.xlsx"

    preview = service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(target))
    assert preview["dry_run"] is True and preview["file_exists"] is False and not target.exists()
    assert preview["totals"]["changed"] == 1

    refused = service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(target), dry_run=False)
    assert refused.get("allowed") is False and not target.exists()

    written = service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(target), dry_run=False, confirm=True)
    assert written["success"] is True and written["dry_run"] is False and written["file_path"] == str(target)
    sheets = {name: values(rows) for name, rows in read_xlsx(target).items()}
    assert list(sheets) == ["Summary", "Added", "Removed", "Moved", "Changed", "Containers moved"]
    assert sheets["Summary"][0] == ["Block", "Before", "After", "Unchanged", "Added", "Removed", "Moved", "Changed"]
    assert sheets["Summary"][1:4] == [
        ["LUM-A", 5, 6, 2, 1, 0, 2, 1],
        ["LUM-B", 3, 2, 1, 0, 1, 1, 0],
        ["Total", 8, 8, 3, 1, 1, 3, 1],
    ]
    assert sheets["Added"][0][:3] == ["Block", "X", "Y"] and sheets["Added"][1][:3] == ["LUM-A", 70, 70]
    assert sheets["Removed"][1][:3] == ["LUM-B", 5, 5]
    assert len(sheets["Moved"]) == 4 and sheets["Moved"][0][:6] == ["Block", "From X", "From Y", "To X", "To Y", "Distance"]
    assert sheets["Changed"][1][:3] == ["LUM-A", 2, 2] and "layer: LIGHT -> EMERGENCY" in sheets["Changed"][1]
    assert sheets["Containers moved"][1][:2] == ["ROOM", "R1"]
    assert any(OLD in str(cell) and NEW in str(cell) for line in sheets["Summary"] for cell in line if cell)


def test_the_file_holds_every_line_even_past_the_limit(tmp_path) -> None:
    service, _, newer = two(allowed_dirs=(str(tmp_path),))
    for number in range(7):
        newer.entities[f"N{number}"] = reference(f"N{number}", "LUM-A", "LIGHT", (200 + number, 0))
    target = tmp_path / "changes.xlsx"
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"], limit=3, file_path=str(target), dry_run=False, confirm=True)
    assert len(result["added"]) == 3
    assert len(read_xlsx(target)["Added"]) == 1 + 7


def test_csv_is_one_table_with_the_kind_of_change_first(tmp_path) -> None:
    service, _, newer = two(allowed_dirs=(str(tmp_path),))
    newer.entities["N1"] = reference("N1", "LUM-A", "LIGHT", (70, 70))
    del newer.entities["L3"]
    target = tmp_path / "changes.csv"
    service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(target), dry_run=False, confirm=True)
    lines = target.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0].split(";")[:4] == ["Change", "Block", "X", "Y"]
    assert [line.split(";")[:2] for line in lines[1:3]] == [["added", "LUM-A"], ["removed", "LUM-B"]]


def test_file_rules_are_those_of_the_schedule(tmp_path) -> None:
    service, _, _ = two(allowed_dirs=(str(tmp_path),))
    with pytest.raises(PathNotAllowedError):
        service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(tmp_path.parent / "elsewhere.xlsx"))
    with pytest.raises(ValidationError):
        service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(tmp_path / "changes.txt"))
    existing = tmp_path / "changes.xlsx"
    existing.write_bytes(b"keep me")
    preview = service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(existing))
    assert preview["file_exists"] is True
    with pytest.raises(ValidationError, match="already exists"):
        service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(existing), dry_run=False, confirm=True)
    assert existing.read_bytes() == b"keep me"
    service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(existing), overwrite=True, dry_run=False, confirm=True)
    assert existing.read_bytes() != b"keep me"


def test_an_unfinished_read_writes_no_file(tmp_path) -> None:
    service, _, newer = two(allowed_dirs=(str(tmp_path),))
    newer.block_placement_sources = lambda scope, patterns, with_attributes=False, document=None: {
        "top": [],
        "definitions": {},
        "complete": False,
        "definitions_scanned": 1,
    }
    target = tmp_path / "changes.xlsx"
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"], file_path=str(target), dry_run=False, confirm=True)
    assert result["success"] is False and result["complete"] is False and not target.exists()


def test_a_file_that_was_exported_again_is_not_searched_for_moves() -> None:
    service, _, newer = two()
    for handle in list(newer.entities):
        entity = newer.entities.pop(handle)
        entity["handle"] = "Q" + handle
        newer.entities["Q" + handle] = entity
    del newer.entities["QL4"]
    # By chance a new luminaire carries the handle of the one that is gone.
    newer.entities["L4"] = reference("L4", "LUM-A", "LIGHT", (70, 70))
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"])
    assert result["handles_used"] is False
    assert row(result, "LUM-A") == (5, 5, 4, 1, 1, 0, 0) and result["moved"] == []
    assert any("exported again" in note for note in result["notes"])


def test_an_edited_copy_says_that_handles_were_used() -> None:
    service, _, _ = edited()
    result = service.compare_block_placements(OLD, NEW, ["LUM-*"])
    assert result["handles_used"] is True and result["totals"]["moved"] == 3
