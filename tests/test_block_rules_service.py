"""check_block_rules and fix_block_layers on the fake adapter."""

from __future__ import annotations

import pytest
from test_lighting_service import build, reference

from zwcad_standard_mcp.errors import ReadOnlyDocumentError, ValidationError, WriteDisabledError

LIGHT_RULE = {"type": "layer", "name_pattern": "LUM-*", "layers": ["LIGHT"]}


def layer(name: str, **state: bool) -> dict:
    return {"name": name, "color": 7, "linetype": "Continuous", "on": True, "locked": False, "frozen": False, **state}


def drawing(*, allow_write: bool = False):
    """The shared fixture with layers, one luminaire on WALLS and the room's LUM-B on POWER.

    Against "luminaires belong on LIGHT" that gives: L4 (direct, WALLS), the two
    copies of the room's LUM-B (own layer POWER, fixable inside the block), and
    the two copies of the room's LUM-A (layer 0, shown on the room's layer ROOMS).
    """
    service, adapter = build(allow_write=allow_write)
    for name in ("LIGHT", "ROOMS", "WALLS", "POWER"):
        adapter.layers[name] = layer(name)
    adapter.entities["L4"]["layer"] = "WALLS"
    adapter.block_contents["ROOM"][1]["layer"] = "POWER"
    return service, adapter


def totals(service) -> dict:
    result = service.cad.count_block_references("model", "LUM-*", None, False, True)
    return {row["block_name"]: row["total_count"] for row in result["data"]}


# --- check_block_rules -----------------------------------------------------------------


def test_layer_rule_reports_direct_and_nested_symbols() -> None:
    service, _ = drawing()
    result = service.check_block_rules([LIGHT_RULE])
    assert result["success"] is True and result["complete"] is True
    assert result["symbols_checked"] == 8 and result["violation_count"] == 5
    assert result["rules"] == [{"rule": 1, **LIGHT_RULE, "checked": 8, "violations": 5}]
    by_path = {violation["path"]: violation for violation in result["violations"]}
    assert set(by_path) == {"L4", "R1/r1", "R2/r1", "R1/r2", "R2/r2"}
    assert by_path["L4"]["fix"] == "change the symbol's layer"
    assert by_path["R1/r2"]["fix"] == "change the symbol's layer"
    assert by_path["R1/r1"]["fix"] == "move the container"
    assert by_path["R2/r1"]["position"] == [39.0, 1.0, 0.0]  # the copy turned by 90 degrees


def test_duplicates_are_found_across_direct_and_nested_symbols() -> None:
    service, adapter = drawing()
    adapter.entities["L9"] = reference("L9", "LUM-A", "LIGHT", (21, 1))  # on top of the room's LUM-A
    adapter.entities["L8"] = reference("L8", "LUM-A", "LIGHT", (2, 2.5))  # half a unit from L1
    result = service.check_block_rules([{"type": "duplicates", "name_pattern": "LUM-*", "tolerance": 1.0}])
    assert result["violation_count"] == 2
    pairs = {frozenset((violation["path"], violation["duplicate_of"])) for violation in result["violations"]}
    assert pairs == {frozenset(("L9", "R1/r1")), frozenset(("L8", "L1"))}


def test_scale_and_hidden_rules() -> None:
    service, adapter = drawing()
    adapter.entities["L2"]["scale"] = [2.0, 2.0, 2.0]
    adapter.entities["R2"]["scale"] = [1.0, 3.0, 1.0]
    adapter.layers["WALLS"]["on"] = False
    result = service.check_block_rules(
        [{"type": "scale", "name_pattern": "LUM-*"}, {"type": "hidden", "name_pattern": "LUM-*"}]
    )
    by_rule: dict[int, set[str]] = {1: set(), 2: set()}
    for violation in result["violations"]:
        by_rule[violation["rule"]].add(violation["path"])
    assert by_rule[1] == {"L2", "R2/r1", "R2/r2"}
    assert by_rule[2] == {"L4"}
    assert [(rule["rule"], rule["violations"]) for rule in result["rules"]] == [(1, 3), (2, 1)]


def test_counts_stay_exact_when_the_list_is_cut_at_the_limit() -> None:
    service, _ = drawing()
    result = service.check_block_rules([LIGHT_RULE], limit=2)
    assert result["violation_count"] == 5 and len(result["violations"]) == 2 and result["truncated"] is True
    assert result["rules"][0]["violations"] == 5


def test_a_bad_rule_is_refused_with_its_number() -> None:
    service, _ = drawing()
    with pytest.raises(ValidationError, match="rule 2"):
        service.check_block_rules([LIGHT_RULE, {"type": "colour"}])
    with pytest.raises(ValidationError):
        service.check_block_rules([])


def test_check_says_when_the_drawing_was_not_read_to_the_end() -> None:
    service, adapter = drawing()
    adapter.block_placement_sources = lambda scope, patterns: {
        "top": [],
        "definitions": {},
        "complete": False,
        "definitions_scanned": 1,
    }
    result = service.check_block_rules([LIGHT_RULE])
    assert result["complete"] is False and "violations" not in result


# --- fix_block_layers: preview ---------------------------------------------------------


def test_preview_of_a_direct_fix_changes_nothing() -> None:
    service, adapter = drawing()
    result = service.fix_block_layers("LUM-*", "LIGHT")
    assert result["success"] is True and result["dry_run"] is True and result["complete"] is True
    assert result["violations_found"] == 5
    assert result["direct"] == {
        "references_to_change": 1,
        "by_block": {"LUM-A": 1},
        "from_layers": {"WALLS": 1},
        "sample_handles": ["L4"],
    }
    assert "nested" not in result
    assert result["symbols_fixed"] == 1 and result["violations_left"] == 4
    assert adapter.entities["L4"]["layer"] == "WALLS"


def test_preview_of_a_nested_fix_says_how_many_placed_symbols_each_change_affects() -> None:
    service, _ = drawing()
    result = service.fix_block_layers("LUM-*", "LIGHT", where="all")
    assert result["nested"]["references_to_change"] == 1
    assert result["nested"]["symbols_affected"] == 2
    assert result["nested"]["changes"] == [
        {"container": "ROOM", "block_name": "LUM-B", "handle": "r2", "from_layer": "POWER", "symbols_affected": 2}
    ]
    assert result["symbols_fixed"] == 3 and result["violations_left"] == 2
    through = result["not_fixed"]["through_container"]
    assert through["count"] == 2 and through["fix"] == "move the container"
    assert {sample["path"] for sample in through["samples"]} == {"R1/r1", "R2/r1"}
    assert any("every placed copy" in warning for warning in result["warnings"])


def test_other_layers_can_be_allowed_besides_the_target() -> None:
    service, _ = drawing()
    result = service.fix_block_layers("LUM-*", "LIGHT", allowed_layers=["POWER", "ROOMS"], where="all")
    assert result["violations_found"] == 1 and result["symbols_fixed"] == 1
    assert "nested" not in result or result["nested"]["references_to_change"] == 0


def test_symbols_inside_an_external_reference_are_never_rewritten() -> None:
    service, adapter = drawing()
    adapter.block_definitions[2]["is_xref"] = True
    result = service.fix_block_layers("LUM-*", "LIGHT", where="all")
    assert "nested" not in result or result["nested"]["references_to_change"] == 0
    assert result["not_fixed"]["in_xref"]["count"] == 4


def test_a_missing_target_layer_is_refused_unless_it_may_be_created() -> None:
    service, _ = drawing()
    with pytest.raises(ValidationError, match="create_layer"):
        service.fix_block_layers("LUM-*", "LUMINAIRES")
    result = service.fix_block_layers("LUM-*", "LUMINAIRES", create_layer=True)
    assert result["target_layer_exists"] is False and result["violations_found"] == 8


def test_target_layer_is_matched_whatever_the_letter_case() -> None:
    service, _ = drawing()
    assert service.fix_block_layers("LUM-*", "light")["target_layer"] == "LIGHT"


@pytest.mark.parametrize("arguments", [("", "LIGHT"), ("LUM-*", " "), ("LUM-*", "LIGHT", None, "everywhere")])
def test_arguments_are_checked(arguments) -> None:
    service, _ = drawing()
    with pytest.raises(ValidationError):
        service.fix_block_layers(*arguments)


# --- fix_block_layers: execution -------------------------------------------------------


def test_nothing_is_changed_without_the_write_switch() -> None:
    service, adapter = drawing(allow_write=False)
    with pytest.raises(WriteDisabledError):
        service.fix_block_layers("LUM-*", "LIGHT", dry_run=False, confirm=True)
    assert adapter.entities["L4"]["layer"] == "WALLS"


def test_nothing_is_changed_without_confirmation() -> None:
    service, adapter = drawing(allow_write=True)
    result = service.fix_block_layers("LUM-*", "LIGHT", dry_run=False)
    assert result.get("allowed") is False and result.get("requires_confirmation") is True
    assert adapter.entities["L4"]["layer"] == "WALLS"


def test_a_read_only_drawing_is_not_changed() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.document["readonly"] = True
    with pytest.raises(ReadOnlyDocumentError):
        service.fix_block_layers("LUM-*", "LIGHT", dry_run=False, confirm=True)


def test_an_unfinished_read_changes_nothing() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.block_placement_sources = lambda scope, patterns: {
        "top": [],
        "definitions": {},
        "complete": False,
        "definitions_scanned": 1,
    }
    assert service.fix_block_layers("LUM-*", "LIGHT")["complete"] is False
    result = service.fix_block_layers("LUM-*", "LIGHT", dry_run=False, confirm=True)
    assert result["success"] is False and result["complete"] is False
    assert adapter.entities["L4"]["layer"] == "WALLS"


def test_fix_moves_the_symbols_and_keeps_every_total() -> None:
    service, adapter = drawing(allow_write=True)
    before = totals(service)
    result = service.fix_block_layers("LUM-*", "LIGHT", where="all", dry_run=False, confirm=True)
    assert result["success"] is True and result["dry_run"] is False
    assert result["result"] == {"references_changed": 2, "failed": []}
    assert adapter.entities["L4"]["layer"] == "LIGHT"
    assert adapter.block_contents["ROOM"][1]["layer"] == "LIGHT"
    assert adapter.block_contents["ROOM"][0]["layer"] == "0"  # shown through its container: left alone
    assert totals(service) == before
    again = service.check_block_rules([LIGHT_RULE])
    assert {violation["path"] for violation in again["violations"]} == {"R1/r1", "R2/r1"}
    assert adapter.undo_depth == 0


def test_direct_fix_leaves_references_inside_blocks_alone() -> None:
    service, adapter = drawing(allow_write=True)
    service.fix_block_layers("LUM-*", "LIGHT", where="direct", dry_run=False, confirm=True)
    assert adapter.entities["L4"]["layer"] == "LIGHT"
    assert adapter.block_contents["ROOM"][1]["layer"] == "POWER"


def test_the_target_layer_is_created_only_when_asked() -> None:
    service, adapter = drawing(allow_write=True)
    service.fix_block_layers("LUM-B", "LUMINAIRES", create_layer=True, dry_run=False, confirm=True)
    assert "LUMINAIRES" in {item["name"] for item in adapter.list_layers(False)}
    assert adapter.entities["L3"]["layer"] == "LUMINAIRES"


def test_a_reference_that_cannot_be_changed_is_reported_and_the_rest_is_done() -> None:
    service, adapter = drawing(allow_write=True)
    adapter.entities["L1"]["layer"] = "WALLS"
    adapter.layers["WALLS"]["locked"] = True
    result = service.fix_block_layers("LUM-*", "LIGHT", where="all", dry_run=False, confirm=True)
    assert result["success"] is False
    assert {failure["handle"] for failure in result["result"]["failed"]} == {"L1", "L4"}
    assert result["result"]["references_changed"] == 1
    assert adapter.block_contents["ROOM"][1]["layer"] == "LIGHT"


def test_when_nothing_is_wrong_nothing_is_touched() -> None:
    service, adapter = drawing(allow_write=True)
    result = service.fix_block_layers("LUM-B", "LIGHT", allowed_layers=["POWER"], dry_run=False, confirm=True)
    assert result["success"] is True and result["result"] == {"references_changed": 0, "failed": []}
    assert adapter.undo_depth == 0
