"""Block counting: service behaviour (fake adapter) and the COM helpers behind it."""
from __future__ import annotations

from collections import Counter

import pytest

from zwcad_standard_mcp.adapters import com
from zwcad_standard_mcp.adapters.fake import FakeCadAdapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.errors import ValidationError, WriteDisabledError
from zwcad_standard_mcp.services import CadService


def build_service(*, allow_write: bool = False) -> tuple[CadService, FakeCadAdapter]:
    adapter = FakeCadAdapter()
    for handle, name, layer in [
        ("20", "LUM-A", "LIGHT"),
        ("21", "LUM-A", "LIGHT"),
        ("22", "LUM-A", "E-EMERGENCY"),
        ("23", "Lum-B", "LIGHT"),
        ("24", "ROOM-GROUP", "0"),
        ("25", "ROOM-GROUP", "0"),
    ]:
        adapter.entities[handle] = {
            "handle": handle,
            "object_name": "AcDbBlockReference",
            "entity_type": "block_reference",
            "layer": layer,
            "layout": "Model",
            "block_name": name,
            "has_attributes": False,
        }
    # One ROOM-GROUP holds 3 LUM-A and one FIXTURE-SET, which holds 2 LUM-B.
    adapter.nested_blocks = {
        "ROOM-GROUP": {"LUM-A": 3, "FIXTURE-SET": 1},
        "FIXTURE-SET": {"Lum-B": 2},
    }
    adapter.block_definitions = [
        {"name": "*Model_Space", "entity_count": 9, "is_layout": True, "is_xref": False},
        {"name": "*D12", "entity_count": 5, "is_layout": False, "is_xref": False},
        {"name": "LUM-A", "entity_count": 4, "is_layout": False, "is_xref": False},
        {"name": "Lum-B", "entity_count": 4, "is_layout": False, "is_xref": False},
        {"name": "ROOM-GROUP", "entity_count": 4, "is_layout": False, "is_xref": False},
        {"name": "FIXTURE-SET", "entity_count": 2, "is_layout": False, "is_xref": False},
    ]
    settings = Settings(adapter="fake", allow_write=allow_write, max_batch_size=20)
    return CadService(adapter, settings), adapter


def rows(result: dict) -> dict[str, dict]:
    return {row["block_name"]: row for row in result["data"]}


def test_count_block_references_counts_every_reference() -> None:
    service, _ = build_service()
    result = service.count_block_references()
    assert result["success"] is True and result["complete"] is True
    # The sample title block in Layout1 plus the six references added above.
    assert result["total_references"] == 7
    assert rows(result)["LUM-A"]["count"] == 3
    assert result["data"][0]["block_name"] == "LUM-A"  # most used first
    assert "nested_count" not in result["data"][0]


def test_count_block_references_pattern_is_case_insensitive() -> None:
    service, _ = build_service()
    result = service.count_block_references(name_pattern="lum-*")
    assert {name: row["count"] for name, row in rows(result).items()} == {"LUM-A": 3, "Lum-B": 1}
    assert result["total_references"] == 4


def test_count_block_references_layer_filter_and_breakdown() -> None:
    service, _ = build_service()
    on_layer = service.count_block_references(layer="light")
    assert {name: row["count"] for name, row in rows(on_layer).items()} == {"LUM-A": 2, "Lum-B": 1}

    by_layer = service.count_block_references(name_pattern="LUM-A", by_layer=True)
    assert rows(by_layer)["LUM-A"]["layers"] == {"LIGHT": 2, "E-EMERGENCY": 1}


def test_count_block_references_scope() -> None:
    service, _ = build_service()
    assert service.count_block_references(scope="paper")["total_references"] == 1
    assert service.count_block_references(scope="model")["total_references"] == 6
    with pytest.raises(ValidationError):
        service.count_block_references(scope="everywhere")


def test_count_block_references_nested_multiplies_through_containers() -> None:
    service, _ = build_service()
    result = service.count_block_references(name_pattern="lum-*", include_nested=True)
    assert result["nested_complete"] is True
    lum_a, lum_b = rows(result)["LUM-A"], rows(result)["Lum-B"]
    # 2 ROOM-GROUP x 3 LUM-A each
    assert (lum_a["count"], lum_a["nested_count"], lum_a["total_count"]) == (3, 6, 9)
    # 2 ROOM-GROUP x 1 FIXTURE-SET x 2 Lum-B each
    assert (lum_b["count"], lum_b["nested_count"], lum_b["total_count"]) == (1, 4, 5)
    assert result["total_nested_references"] == 10


def test_count_block_references_reports_blocks_that_only_occur_nested() -> None:
    service, _ = build_service()
    result = service.count_block_references(include_nested=True)
    fixture = rows(result)["FIXTURE-SET"]
    assert (fixture["count"], fixture["nested_count"]) == (0, 2)


def test_count_block_references_limit_truncates() -> None:
    service, _ = build_service()
    result = service.count_block_references(limit=2)
    assert len(result["data"]) == 2
    assert result["truncated"] is True
    assert result["distinct_blocks"] == 4
    assert result["total_references"] == 7  # totals are not affected by the limit


def test_list_block_definitions_skips_anonymous_blocks_by_default() -> None:
    service, _ = build_service()
    result = service.list_block_definitions()
    names = [block["name"] for block in result["data"]]
    assert "*D12" not in names and "*Model_Space" in names
    assert result["anonymous_skipped"] == 1
    assert result["total_definitions"] == 6
    assert result["truncated"] is False

    with_anonymous = service.list_block_definitions(include_anonymous=True)
    assert "*D12" in [block["name"] for block in with_anonymous["data"]]


def test_list_block_definitions_pattern_and_limit() -> None:
    service, _ = build_service()
    result = service.list_block_definitions(name_pattern="LUM*")
    assert [block["name"] for block in result["data"]] == ["LUM-A", "Lum-B"]

    limited = service.list_block_definitions(limit=1)
    assert limited["count"] == 1 and limited["truncated"] is True and limited["matching"] == 5


# --- rename and replace ------------------------------------------------------


def counts(service: CadService, **kwargs: object) -> dict[str, tuple[int, int]]:
    result = service.count_block_references(include_nested=True, **kwargs)
    return {row["block_name"]: (row["count"], row["nested_count"]) for row in result["data"]}


def test_rename_block_preview_changes_nothing() -> None:
    service, adapter = build_service()
    result = service.rename_block("lum-a", "LUM-SV")
    assert result["dry_run"] is True
    assert result["planned"]["old_name"] == "LUM-A"
    assert result["planned"]["new_name"] == "LUM-SV"
    assert result["planned"]["direct_references"] == 3
    assert adapter.get_block_definition_info("LUM-A") is not None
    assert adapter.get_block_definition_info("LUM-SV") is None


def test_rename_block_needs_write_switch_and_confirmation() -> None:
    locked, _ = build_service()
    with pytest.raises(WriteDisabledError):
        locked.rename_block("LUM-A", "LUM-SV", dry_run=False, confirm=True)

    service, adapter = build_service(allow_write=True)
    refused = service.rename_block("LUM-A", "LUM-SV", dry_run=False)
    assert refused.get("allowed") is False
    assert adapter.get_block_definition_info("LUM-SV") is None


def test_rename_block_keeps_counts_and_follows_into_containers() -> None:
    service, adapter = build_service(allow_write=True)
    before = counts(service)
    result = service.rename_block("LUM-A", "LUM-SV", dry_run=False, confirm=True)
    assert result["success"] is True and result["verified"] is True
    assert result["direct_references_after"] == 3
    after = counts(service)
    assert "LUM-A" not in after
    assert after["LUM-SV"] == before["LUM-A"] == (3, 6)
    assert adapter.nested_blocks["ROOM-GROUP"] == {"LUM-SV": 3, "FIXTURE-SET": 1}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("LUM-A", "Lum-B"),  # target exists
        ("LUM-A", "LUM-A"),  # same name
        ("LUM-A", "bad*name"),  # invalid characters
        ("NOPE", "LUM-SV"),  # unknown block
        ("*Model_Space", "LAYOUT"),  # layout block
        ("*D12", "DIM"),  # internal block
    ],
)
def test_rename_block_rejects_bad_requests(old: str, new: str) -> None:
    service, _ = build_service(allow_write=True)
    with pytest.raises(ValidationError):
        service.rename_block(old, new, dry_run=False, confirm=True)


def test_rename_block_may_change_only_letter_case() -> None:
    service, adapter = build_service(allow_write=True)
    result = service.rename_block("Lum-B", "LUM-B", dry_run=False, confirm=True)
    assert result["success"] is True
    assert adapter.get_block_definition_info("lum-b")["name"] == "LUM-B"


def test_replace_direct_preview_reports_counts_by_layer() -> None:
    service, adapter = build_service()
    result = service.replace_block_references("LUM-A", "Lum-B")
    assert result["dry_run"] is True and "nested" not in result
    assert result["direct"]["count"] == 3
    assert result["direct"]["by_layer"] == {"LIGHT": 2, "E-EMERGENCY": 1}
    assert sorted(result["direct"]["sample_handles"]) == ["20", "21", "22"]
    assert adapter.entities["20"]["block_name"] == "LUM-A"  # nothing changed


def test_replace_direct_executes_and_leaves_nested_alone() -> None:
    service, _ = build_service(allow_write=True)
    result = service.replace_block_references("LUM-A", "Lum-B", dry_run=False, confirm=True)
    assert result["success"] is True
    assert result["result"]["direct_replaced"] == 3
    assert result["result"]["nested_references_replaced"] == 0
    after = counts(service)
    assert after["LUM-A"] == (0, 6)  # only the nested ones remain
    assert after["Lum-B"] == (4, 4)


def test_replace_direct_can_be_limited_to_a_layer_or_handles() -> None:
    service, adapter = build_service(allow_write=True)
    by_layer = service.replace_block_references(
        "LUM-A", "Lum-B", layer="e-emergency", dry_run=False, confirm=True
    )
    assert by_layer["result"]["direct_replaced"] == 1
    assert adapter.entities["22"]["block_name"] == "Lum-B"
    assert adapter.entities["20"]["block_name"] == "LUM-A"

    by_handle = service.replace_block_references(
        "LUM-A", "Lum-B", handles=["20", "23", "999"], dry_run=False, confirm=True
    )
    assert by_handle["result"]["direct_replaced"] == 1
    assert {item["handle"] for item in by_handle["direct"]["skipped"]} == {"23", "999"}
    assert adapter.entities["21"]["block_name"] == "LUM-A"


def test_replace_nested_preview_says_how_many_symbols_change() -> None:
    service, adapter = build_service()
    result = service.replace_block_references("LUM-A", "Lum-B", where="nested")
    nested = result["nested"]
    assert result["nested_complete"] is True and "direct" not in result
    assert nested["containers"] == [
        {"block_name": "ROOM-GROUP", "references_inside": 3, "placed_instances": 2, "symbols_affected": 6}
    ]
    assert (nested["references_to_change"], nested["symbols_affected"]) == (3, 6)
    assert adapter.nested_blocks["ROOM-GROUP"]["LUM-A"] == 3  # nothing changed


def test_replace_nested_changes_every_copy_of_the_container() -> None:
    service, _ = build_service(allow_write=True)
    result = service.replace_block_references(
        "LUM-A", "Lum-B", where="nested", dry_run=False, confirm=True
    )
    assert result["success"] is True
    assert result["result"]["nested_replaced"] == {"ROOM-GROUP": 3}
    assert result["result"]["direct_replaced"] == 0
    after = counts(service)
    assert after["LUM-A"] == (3, 0)
    assert after["Lum-B"] == (1, 4 + 6)


def test_replace_all_and_inside_blocks_filter() -> None:
    service, _ = build_service(allow_write=True)
    limited = service.replace_block_references(
        "Lum-B", "LUM-A", where="nested", inside_blocks=["room-group"]
    )
    assert limited["nested"]["containers"] == []  # Lum-B is inside FIXTURE-SET, not ROOM-GROUP

    everything = service.replace_block_references(
        "Lum-B", "LUM-A", where="all", dry_run=False, confirm=True
    )
    assert everything["result"]["direct_replaced"] == 1
    assert everything["result"]["nested_replaced"] == {"FIXTURE-SET": 2}
    assert "Lum-B" not in counts(service)


def test_replace_never_makes_a_block_contain_itself() -> None:
    service, adapter = build_service(allow_write=True)
    # ROOM-GROUP contains FIXTURE-SET, so it must not be put inside FIXTURE-SET.
    result = service.replace_block_references(
        "Lum-B", "ROOM-GROUP", where="nested", dry_run=False, confirm=True
    )
    assert result["nested"]["containers"] == []
    assert "FIXTURE-SET" in result["nested"]["excluded"]
    assert result["result"]["nested_references_replaced"] == 0
    assert adapter.nested_blocks["FIXTURE-SET"] == {"Lum-B": 2}


def test_replace_needs_write_switch_and_confirmation() -> None:
    locked, _ = build_service()
    with pytest.raises(WriteDisabledError):
        locked.replace_block_references("LUM-A", "Lum-B", dry_run=False, confirm=True)

    service, adapter = build_service(allow_write=True)
    refused = service.replace_block_references("LUM-A", "Lum-B", dry_run=False)
    assert refused.get("allowed") is False
    assert adapter.entities["20"]["block_name"] == "LUM-A"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"old_name": "LUM-A", "new_name": "lum-a"},
        {"old_name": "LUM-A", "new_name": "NOPE"},
        {"old_name": "NOPE", "new_name": "LUM-A"},
        {"old_name": "LUM-A", "new_name": "Lum-B", "where": "everywhere"},
        {"old_name": "LUM-A", "new_name": "Lum-B", "inside_blocks": ["ROOM-GROUP"]},
        {"old_name": "LUM-A", "new_name": "Lum-B", "where": "nested", "handles": ["20"]},
        {"old_name": "LUM-A", "new_name": "Lum-B", "where": "nested", "inside_blocks": ["NOPE"]},
        {"old_name": "LUM-A", "new_name": "*Model_Space"},
    ],
)
def test_replace_rejects_bad_requests(kwargs: dict) -> None:
    service, _ = build_service(allow_write=True)
    with pytest.raises(ValidationError):
        service.replace_block_references(**kwargs)


# --- COM helpers (no ZWCAD needed) -----------------------------------------


def test_nested_totals_multiplies_and_adds() -> None:
    children = {"ROOM": {"LUM": 3, "SET": 1}, "SET": {"LUM": 2}}
    nested = com._nested_totals({"ROOM": 10, "LUM": 4}, lambda name: children.get(name, {}))
    # 10 rooms x (3 direct + 1 set x 2)
    assert nested == Counter({"LUM": 50, "SET": 10})


def test_nested_totals_shared_container_is_counted_per_parent() -> None:
    children = {"A": {"SHARED": 1}, "B": {"SHARED": 2}, "SHARED": {"LUM": 5}}
    nested = com._nested_totals({"A": 2, "B": 3}, lambda name: children.get(name, {}))
    assert nested["SHARED"] == 2 * 1 + 3 * 2
    assert nested["LUM"] == (2 * 1 + 3 * 2) * 5


def test_nested_totals_survives_circular_definitions() -> None:
    children = {"A": {"B": 1}, "B": {"A": 1}}
    nested = com._nested_totals({"A": 1}, lambda name: children.get(name, {}))
    assert nested == Counter({"B": 1, "A": 1})


def test_name_matcher_and_filter() -> None:
    match = com._name_matcher("*light*")
    assert match("392 - LIGHT") and match("spot light symbol") and not match("A$C35E5126D")
    exact = com._name_matcher("A$C35E5126D")
    assert exact("a$c35e5126d") and not exact("A$C35E5126DX")
    assert com._name_matcher(None)("anything")
    assert com._name_matcher("ka?")("ka8") and not com._name_matcher("ka?")("ka10")
    # '*' and '?' stay wildcards, letters match either case, the rest is literal
    assert com._name_filter("*Lt-1?") == "*[lL][tT]`-1?"


def test_anonymous_block_detection() -> None:
    assert com._is_anonymous_block("*D123") and com._is_anonymous_block("*U7")
    assert not com._is_anonymous_block("*Model_Space")
    assert not com._is_anonymous_block("*Paper_Space0")
    assert not com._is_anonymous_block("392 - LIGHT")


class _StubDispatch:
    """Minimal IDispatch stand-in: named properties with per-object DISPIDs."""

    def __init__(self, props: dict[str, object], dispids: dict[str, int], members: list | None = None):
        self._props, self._dispids, self._members = props, dispids, members or []

    def GetIDsOfNames(self, name: str) -> int:
        return self._dispids[name]

    def Invoke(self, dispid: int, _lcid: int, _flags: int, _want_result: bool, *args: object) -> object:
        name = next(key for key, value in self._dispids.items() if value == dispid)
        if name == "Item":
            return self._members[args[0]]
        return self._props[name]

    def InvokeTypes(self, *_args: object) -> object:
        raise RuntimeError("no enumerator")


class _StubPythoncom:
    DISPATCH_PROPERTYGET = 2
    DISPATCH_METHOD = 1
    DISPID_NEWENUM = -4
    IID_IEnumVARIANT = "IEnumVARIANT"
    IID_IDispatch = "IDispatch"


def test_raw_reader_keeps_collection_count_apart_from_member_count() -> None:
    member_ids = {"Name": 1, "Count": 2}
    members = [
        _StubDispatch({"Name": "LUM-A", "Count": 4}, member_ids),
        _StubDispatch({"Name": "LUM-B", "Count": 7}, member_ids),
    ]
    collection = _StubDispatch({"Count": 2}, {"Item": 0, "Count": 9}, members)
    reader = com._RawReader(collection, _StubPythoncom)

    assert reader.count() == 2
    listed = [(reader.get(m, "Name"), reader.get(m, "Count")) for m in reader.items()]
    assert listed == [("LUM-A", 4), ("LUM-B", 7)]
    assert [reader.get(m, "Name") for m in reader.items(1)] == ["LUM-B"]
    assert reader.get(members[0], "Missing", "fallback") == "fallback"
