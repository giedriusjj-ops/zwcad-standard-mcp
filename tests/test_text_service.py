"""find_text and replace_text on the fake adapter; labels inside blocks as room names."""

from __future__ import annotations

import pytest
from test_lighting_service import build, groups

from zwcad_standard_mcp.errors import ReadOnlyDocumentError, ValidationError, WriteDisabledError

SWAP = [{"find": "1-1", "replace": "1-2"}, {"find": "1-2", "replace": "1-1"}]


def drawing(*, allow_write: bool = False):
    """Circuit labels: in the drawing, inside the room block (placed twice) and as an attribute.

    Showing "1-2": C1, C2 (with a formatting code), t1 inside ROOM (two placed
    copies) and attribute a1 of luminaire L1. Showing "1-1": t2 inside ROOM.
    C3 "11-2" and C4 "1-25" only contain it.
    """
    service, adapter = build(allow_write=allow_write)
    adapter.layers["CIRCUIT"] = {"name": "CIRCUIT", "color": 7, "linetype": "Continuous", "on": True, "locked": False, "frozen": False}
    adapter.labels += [
        {"handle": "C1", "layer": "CIRCUIT", "kind": "text", "text": "1-2", "position": [0.0, 0.0, 0.0]},
        {"handle": "C2", "layer": "CIRCUIT", "kind": "mtext", "text": r"\A1;1-2", "position": [1.0, 0.0, 0.0]},
        {"handle": "C3", "layer": "CIRCUIT", "kind": "text", "text": "11-2", "position": [2.0, 0.0, 0.0]},
        {"handle": "C4", "layer": "CIRCUIT", "kind": "text", "text": "1-25", "position": [3.0, 0.0, 0.0]},
    ]
    adapter.block_texts = {
        "ROOM": [
            {"handle": "t1", "layer": "CIRCUIT", "kind": "mtext", "text": r"\A1;1-2", "position": [2.0, 2.0, 0.0]},
            {"handle": "t2", "layer": "CIRCUIT", "kind": "text", "text": "1-1", "position": [3.0, 2.0, 0.0]},
        ]
    }
    adapter.entities["L1"]["attributes"] = [{"tag": "CIRCUIT", "text": "1-2", "handle": "a1", "constant": False}]
    return service, adapter


def raw_texts(adapter) -> dict[str, str]:
    found = adapter.list_text_objects("all", None, None, "model")
    return {item["handle"]: item["raw"] for item in found["objects"]}


# --- find_text -------------------------------------------------------------------------


def test_whole_match_counts_objects_and_visible_labels() -> None:
    service, _ = drawing()
    result = service.find_text("1-2")
    assert result["success"] is True and result["complete"] is True
    assert result["objects"] == 4 and result["labels"] == 5
    assert {sample["handle"] for sample in result["samples"]} == {"C1", "C2", "t1", "a1"}
    nested = next(sample for sample in result["samples"] if sample["handle"] == "t1")
    assert nested == {
        "handle": "t1",
        "kind": "mtext",
        "layer": "CIRCUIT",
        "container": "ROOM",
        "tag": None,
        "text": "1-2",
        "labels": 2,
    }
    attribute = next(sample for sample in result["samples"] if sample["handle"] == "a1")
    assert attribute["kind"] == "attribute" and attribute["tag"] == "CIRCUIT" and attribute["container"] is None


def test_counts_per_layer_container_and_kind() -> None:
    service, _ = drawing()
    result = service.find_text("1-2")
    assert result["by_layer"] == {"CIRCUIT": {"objects": 3, "labels": 4}, "LIGHT": {"objects": 1, "labels": 1}}
    assert result["by_container"] == {"(drawing)": {"objects": 3, "labels": 3}, "ROOM": {"objects": 1, "labels": 2}}
    assert result["by_kind"] == {"attribute": {"objects": 1, "labels": 1}, "mtext": {"objects": 2, "labels": 3}, "text": {"objects": 1, "labels": 1}}


def test_contains_match_also_finds_longer_labels() -> None:
    service, _ = drawing()
    result = service.find_text("1-2", match="contains")
    assert result["objects"] == 6 and result["labels"] == 7


def test_search_can_be_limited_to_the_drawing_or_to_blocks() -> None:
    service, _ = drawing()
    direct = service.find_text("1-2", where="direct")
    assert (direct["objects"], direct["labels"]) == (3, 3)
    nested = service.find_text("1-2", where="nested")
    assert (nested["objects"], nested["labels"]) == (1, 2)


def test_search_can_be_limited_by_layer_and_by_container() -> None:
    service, adapter = drawing()
    by_layer = service.find_text("1-2", layer="circuit")
    assert (by_layer["objects"], by_layer["labels"]) == (3, 4)
    adapter.block_texts["OTHER"] = [{"handle": "o1", "layer": "CIRCUIT", "kind": "text", "text": "1-2", "position": [0.0, 0.0, 0.0]}]
    by_block = service.find_text("1-2", where="nested", inside_blocks=["RO*"])
    assert {sample["handle"] for sample in by_block["samples"]} == {"t1"}


def test_text_inside_a_block_that_is_not_placed_is_not_counted() -> None:
    service, adapter = drawing()
    adapter.block_texts["UNUSED"] = [{"handle": "u1", "layer": "CIRCUIT", "kind": "text", "text": "1-2", "position": [0.0, 0.0, 0.0]}]
    assert service.find_text("1-2")["objects"] == 4


def test_letter_case_can_be_ignored() -> None:
    service, _ = drawing()
    assert service.find_text("k1")["objects"] == 0
    assert service.find_text("k1", case_sensitive=False)["objects"] == 1


def test_samples_are_cut_at_the_limit_but_counts_stay_exact() -> None:
    service, _ = drawing()
    result = service.find_text("1-2", limit=2)
    assert result["objects"] == 4 and len(result["samples"]) == 2 and result["truncated"] is True


@pytest.mark.parametrize(
    "arguments",
    [
        {"text": " "},
        {"text": "1-2", "match": "starts"},
        {"text": "1-2", "where": "everywhere"},
        {"text": "1-2", "where": "direct", "inside_blocks": ["ROOM"]},
    ],
)
def test_find_checks_its_arguments(arguments) -> None:
    service, _ = drawing()
    with pytest.raises(ValidationError):
        service.find_text(**arguments)


def test_find_says_when_the_drawing_was_not_read_to_the_end() -> None:
    service, adapter = drawing()
    adapter.list_text_objects = lambda where, layer, inside_blocks, scope: {"objects": [], "instances": {}, "complete": False}
    result = service.find_text("1-2")
    assert result["complete"] is False and "objects" not in result


# --- replace_text: preview -------------------------------------------------------------


def test_preview_of_a_swap_shows_old_and_new_and_changes_nothing() -> None:
    service, adapter = drawing()
    before = raw_texts(adapter)
    result = service.replace_text(SWAP)
    assert result["success"] is True and result["dry_run"] is True and result["complete"] is True
    assert result["objects_to_change"] == 5 and result["labels_affected"] == 7
    assert result["by_replacement"] == [
        {"find": "1-1", "replace": "1-2", "objects": 1, "labels": 2},
        {"find": "1-2", "replace": "1-1", "objects": 4, "labels": 5},
    ]
    samples = {sample["handle"]: sample for sample in result["samples"]}
    assert samples["t1"]["old"] == "1-2" and samples["t1"]["new"] == "1-1" and samples["t1"]["labels"] == 2
    assert samples["t2"]["old"] == "1-1" and samples["t2"]["new"] == "1-2"
    assert any("every placed copy" in warning for warning in result["warnings"])
    assert raw_texts(adapter) == before


def test_whole_match_leaves_longer_labels_alone() -> None:
    service, _ = drawing()
    result = service.replace_text([{"find": "1-2", "replace": "9-2"}])
    assert {sample["handle"] for sample in result["samples"]} == {"C1", "C2", "t1", "a1"}


def test_a_match_interrupted_by_formatting_is_listed_and_not_changed() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.labels.append({"handle": "S1", "layer": "CIRCUIT", "kind": "mtext", "text": r"1\H0.5x;-2", "position": [9.0, 0.0, 0.0]})
    preview = service.replace_text([{"find": "1-2", "replace": "9-2"}])
    assert preview["skipped"] == [
        {"handle": "S1", "kind": "mtext", "layer": "CIRCUIT", "container": None, "text": "1-2", "reason": "formatting inside the match"}
    ]
    service.replace_text([{"find": "1-2", "replace": "9-2"}], dry_run=False, confirm=True)
    assert raw_texts(adapter)["S1"] == r"1\H0.5x;-2"


def test_text_inside_an_external_reference_is_never_rewritten() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.block_definitions[2]["is_xref"] = True
    result = service.replace_text([{"find": "1-2", "replace": "9-2"}], dry_run=False, confirm=True)
    assert {item["handle"]: item["reason"] for item in result["skipped"]} == {"t1": "inside an external reference"}
    assert raw_texts(adapter)["t1"] == r"\A1;1-2"
    assert raw_texts(adapter)["C1"] == "9-2"


def test_a_replacement_that_would_leave_a_label_empty_is_skipped() -> None:
    service, _ = drawing()
    result = service.replace_text([{"find": "1-2", "replace": ""}], match="contains")
    reasons = {item["handle"]: item["reason"] for item in result["skipped"]}
    assert reasons["C1"] == "the label would be empty"
    assert {sample["handle"]: sample["new"] for sample in result["samples"]} == {"C3": "1", "C4": "5"}


@pytest.mark.parametrize(
    "replacements",
    [
        [],
        [{"find": "", "replace": "x"}],
        [{"find": "1-2"}],
        [{"replace": "x"}],
        ["1-2"],
        [{"find": "1-2", "replace": "a"}, {"find": "1-2", "replace": "b"}],
        [{"find": "1-2", "replace": "1-2"}],
    ],
)
def test_replacements_are_checked(replacements) -> None:
    service, _ = drawing()
    with pytest.raises(ValidationError):
        service.replace_text(replacements)


def test_two_searches_differing_only_in_letter_case_clash_when_case_is_ignored() -> None:
    service, _ = drawing()
    pairs = [{"find": "k1", "replace": "a"}, {"find": "K1", "replace": "b"}]
    assert service.replace_text(pairs)["objects_to_change"] == 1
    with pytest.raises(ValidationError):
        service.replace_text(pairs, case_sensitive=False)


# --- replace_text: execution -----------------------------------------------------------


def test_nothing_is_replaced_without_the_write_switch() -> None:
    service, adapter = drawing(allow_write=False)
    with pytest.raises(WriteDisabledError):
        service.replace_text(SWAP, dry_run=False, confirm=True)
    assert raw_texts(adapter)["C1"] == "1-2"


def test_nothing_is_replaced_without_confirmation() -> None:
    service, adapter = drawing(allow_write=True)
    result = service.replace_text(SWAP, dry_run=False)
    assert result.get("allowed") is False and result.get("requires_confirmation") is True
    assert raw_texts(adapter)["C1"] == "1-2"


def test_a_read_only_drawing_is_not_changed() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.document["readonly"] = True
    with pytest.raises(ReadOnlyDocumentError):
        service.replace_text(SWAP, dry_run=False, confirm=True)


def test_an_unfinished_read_replaces_nothing() -> None:
    service, adapter = drawing(allow_write=True)
    before = raw_texts(adapter)
    original = adapter.list_text_objects
    adapter.list_text_objects = lambda where, layer, inside_blocks, scope: {"objects": [], "instances": {}, "complete": False}
    assert service.replace_text(SWAP)["complete"] is False
    result = service.replace_text(SWAP, dry_run=False, confirm=True)
    assert result["success"] is False and result["complete"] is False
    adapter.list_text_objects = original
    assert raw_texts(adapter) == before


def test_a_swap_in_one_call_exchanges_both_counts_and_keeps_formatting() -> None:
    service, adapter = drawing(allow_write=True)
    before = (service.find_text("1-1")["labels"], service.find_text("1-2")["labels"])
    result = service.replace_text(SWAP, dry_run=False, confirm=True)
    assert result["success"] is True and result["dry_run"] is False
    assert result["result"] == {"objects_changed": 5, "labels_changed": 7, "failed": []}
    after = (service.find_text("1-1")["labels"], service.find_text("1-2")["labels"])
    assert before == (2, 5) and after == (5, 2)
    texts = raw_texts(adapter)
    assert texts["C1"] == "1-1" and texts["C2"] == r"\A1;1-1" and texts["t1"] == r"\A1;1-1"
    assert texts["t2"] == "1-2" and texts["a1"] == "1-1"
    assert texts["C3"] == "11-2" and texts["C4"] == "1-25"
    assert adapter.undo_depth == 0


def test_replacement_limited_to_one_block() -> None:
    service, adapter = drawing(allow_write=True)
    result = service.replace_text(
        [{"find": "1-2", "replace": "9-2"}], where="nested", inside_blocks=["ROOM"], dry_run=False, confirm=True
    )
    assert result["result"]["objects_changed"] == 1 and result["result"]["labels_changed"] == 2
    texts = raw_texts(adapter)
    assert texts["t1"] == r"\A1;9-2" and texts["C1"] == "1-2"


def test_an_object_that_cannot_be_changed_is_reported_and_the_rest_is_done() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.labels.append({"handle": "X1", "layer": "LOCKED", "kind": "text", "text": "1-2", "position": [0.0, 9.0, 0.0]})
    adapter.layers["LOCKED"] = {"name": "LOCKED", "color": 7, "linetype": "Continuous", "on": True, "locked": True, "frozen": False}
    result = service.replace_text([{"find": "1-2", "replace": "9-2"}], dry_run=False, confirm=True)
    assert result["success"] is False
    assert [failure["handle"] for failure in result["result"]["failed"]] == ["X1"]
    assert result["result"]["objects_changed"] == 4
    assert raw_texts(adapter)["X1"] == "1-2" and raw_texts(adapter)["C1"] == "9-2"


def test_a_text_that_changed_since_it_was_read_is_not_overwritten() -> None:
    _, adapter = drawing(allow_write=True)
    results = adapter.set_text_values([{"handle": "C1", "old": "something else", "new": "9-2"}])
    assert results[0]["success"] is False and raw_texts(adapter)["C1"] == "1-2"


# --- labels inside blocks name rooms -----------------------------------------------------


def test_a_label_inside_a_block_names_the_outline_it_lands_in() -> None:
    service, adapter = build()
    adapter.block_texts = {"ROOM": [{"handle": "n1", "layer": "IN-ROOM", "kind": "mtext", "text": r"\A1;K9", "position": [2.0, 1.0, 0.0]}]}
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", label_layer="IN-ROOM")
    by_area = groups(result, "area")
    assert by_area["Z2"]["label"] == "K9"  # the first room copy lies in zone Z2
    assert by_area["Z1"]["label"] is None


def test_a_label_inside_the_room_block_names_each_placed_copy() -> None:
    service, adapter = build()
    adapter.block_texts = {"ROOM": [{"handle": "n1", "layer": "IN-ROOM", "kind": "text", "text": "K9", "position": [2.0, 1.0, 0.0]}]}
    result = service.count_blocks_by_area(["LUM-*"], group_by="container", per_copy=True, label_layer="IN-ROOM")
    assert [group["label"] for group in result["groups"]] == ["K9", "K9"]


def test_an_attribute_on_the_label_layer_names_an_outline() -> None:
    service, adapter = build()
    adapter.entities["L3"]["attributes"] = [{"tag": "NUMBER", "text": "A-7", "handle": "at1", "constant": False, "layer": "TAGS"}]
    result = service.count_blocks_by_area(["LUM-*"], area_layer="ZONES", label_layer="TAGS")
    assert groups(result, "area")["Z1"]["label"] == "A-7"


def test_areas_wait_until_labels_inside_blocks_are_read() -> None:
    service, adapter = build()
    adapter.list_text_objects = lambda where, layer, inside_blocks, scope: {"objects": [], "instances": {}, "complete": False}
    assert service.measure_areas("ZONES", "ROOM-NO")["complete"] is False
    assert service.measure_areas("ZONES")["success"] is True and "outlines" in service.measure_areas("ZONES")
