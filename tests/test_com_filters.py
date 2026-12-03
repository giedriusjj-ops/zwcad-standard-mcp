"""Pure helpers behind the ZWCAD-side selection filters (no COM needed)."""
import pytest

from zwcad_standard_mcp.adapters import com


def test_wildcard_escape_neutralizes_special_characters():
    assert com._wildcard_escape("A-WALL") == "A`-WALL"
    assert com._wildcard_escape("plan*,[1].dwg") == "plan`*`,`[1`]`.dwg"
    assert com._wildcard_escape("LIGHT") == "LIGHT"


def test_wildcard_contains_ignores_letter_case():
    assert com._wildcard_contains_any_case("el") == "*[eE][lL]*"
    # digits stay literal, wildcard characters are escaped
    assert com._wildcard_contains_any_case("2-1") == "*2`-1*"
    # non-ASCII letters get both cases too
    assert com._wildcard_contains_any_case("ų") == "*[ųŲ]*"


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        (None, None),
        ("", None),
        ("line", "LINE"),
        ("LINE", "LINE"),
        ("block_reference", "INSERT"),
        ("insert", "INSERT"),
        ("AcDbBlockReference", "INSERT"),
        ("AcDbHatch", "HATCH"),
        ("hatch", "HATCH"),
        ("AcDbPolyline", "LWPOLYLINE"),
        ("lwpolyline", "LWPOLYLINE"),
        ("AcDbRotatedDimension", "DIMENSION"),
        ("dimension", "DIMENSION"),
        ("AcDbMLeader", "MULTILEADER"),
        (" mtext ", "MTEXT"),
    ],
)
def test_dxf_type_for_known_types(requested, expected):
    assert com._dxf_type_for(requested) == expected


def test_dxf_type_for_unknown_type_requests_fallback():
    with pytest.raises(com._FastPathUnavailable):
        com._dxf_type_for("AcDbSomethingVendorSpecific")


def test_every_alias_maps_to_a_dxf_type():
    for alias in com._OBJECT_ALIASES:
        assert com._dxf_type_for(alias) in com._DXF_TYPES
