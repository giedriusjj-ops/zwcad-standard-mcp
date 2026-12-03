"""Parts of the ZWCAD adapter that can be checked with stand-in objects (no ZWCAD needed)."""

from __future__ import annotations

import contextlib
from collections import Counter

import pytest

from zwcad_standard_mcp.adapters import com
from zwcad_standard_mcp.errors import ZWCADMCPError


def adapter() -> com.ComCadAdapter:
    made = com.ComCadAdapter()
    made._undo_group = contextlib.nullcontext  # never touches a running ZWCAD
    return made


# --- every finished answer is read fresh ------------------------------------------------


def test_releasing_readings_forgets_everything_that_was_read() -> None:
    made = adapter()
    made._definition_cache = {"ROOM": Counter({"LUM": 2})}
    made._reference_cache = {("", "A1"): object()}
    made._length_done = {"cable": {"objects": 1, "length": 5.0, "curves": 0}}
    made._definition_lengths = {"room": {"layers": {}, "curves": {}}}
    made._direct_texts_done = {("Model", "TEXT"): [{"raw": "old"}]}
    made._definition_texts = {"room": [{"raw": "old"}]}
    made._document_sources = {("c:/a.dwg", 1): (("key",), {"complete": True}, 1e18)}
    made._definition_cache_key = ("c:/a.dwg",)
    made._definition_cache_expires = 1e18
    made.release_readings()
    for name in (
        "_definition_cache", "_reference_cache", "_length_done", "_definition_lengths",
        "_direct_texts_done", "_definition_texts", "_document_sources",
    ):
        assert getattr(made, name) == {}, name
    assert made._definition_cache_key is None and made._definition_cache_expires == 0.0


def test_a_change_to_the_drawing_also_forgets_what_was_read_from_other_open_drawings() -> None:
    made = adapter()
    made._document_sources = {("c:/a.dwg", 1): (("key",), {"complete": True}, 1e18)}
    made._invalidate_block_cache()
    assert made._document_sources == {}


# --- switching to another open drawing and back -------------------------------------------


class Drawing:
    def __init__(self, name: str, app: App, stubborn: bool = False) -> None:
        self.Name, self.FullName, self.HWND = name, f"C:/work/{name}", hash(name) % 1000
        self._app, self._stubborn = app, stubborn

    def Activate(self) -> None:
        if not self._stubborn:
            self._app.active = self


class App:
    active: Drawing


def switching(monkeypatch: pytest.MonkeyPatch, stubborn: bool) -> tuple[com.ComCadAdapter, Drawing, Drawing]:
    monkeypatch.setattr(com, "_ACTIVATE_WAIT_SECONDS", 0.3)
    app = App()
    mine, other = Drawing("mine.dwg", app, stubborn=stubborn), Drawing("other.dwg", app)
    app.active = mine
    made = adapter()
    made._doc = lambda: app.active
    return made, mine, other


def test_the_drawing_that_was_active_is_active_again_afterwards(monkeypatch: pytest.MonkeyPatch) -> None:
    made, mine, other = switching(monkeypatch, stubborn=False)
    with made._as_active(other):
        assert made._doc() is other
    assert made._doc() is mine


def test_failing_to_switch_back_is_an_error_that_names_both_drawings(monkeypatch: pytest.MonkeyPatch) -> None:
    made, _mine, other = switching(monkeypatch, stubborn=True)
    with pytest.raises(ZWCADMCPError) as caught, made._as_active(other):
        pass
    assert "mine.dwg" in str(caught.value) and "other.dwg" in str(caught.value)
    assert "active" in str(caught.value)


# --- how often a block is shown ----------------------------------------------------------


def test_shown_times_multiplies_through_nesting() -> None:
    shown = com._shown_times({"ROOM": 3}, {"ROOM": ["TAG", "Set"], "Set": ["TAG", "TAG"]})
    assert shown == Counter({"room": 3, "set": 3, "tag": 9})


def test_shown_times_ends_on_blocks_that_contain_each_other() -> None:
    shown = com._shown_times({"A": 2}, {"A": ["B", "B"], "B": ["A"]})
    assert shown["b"] == 4 and shown["a"] >= 2


# --- lengths ---------------------------------------------------------------------------


def test_circles_have_a_length_and_multilines_are_listed_as_not_measured() -> None:
    assert com._LENGTH_PROPERTIES["CIRCLE"] == "Circumference"
    assert com._LENGTH_OBJECTS["acdbcircle"] == "Circumference"
    assert {"SPLINE", "ELLIPSE", "MLINE", "HELIX"} <= set(com._NOT_MEASURED_DXF.split(","))
    assert {"acdbspline", "acdbellipse", "acdbmline", "acdbhelix"} <= com._CURVE_OBJECTS


# --- replacing a text ---------------------------------------------------------------------


class Text:
    """A text object whose new value ZWCAD may store differently from what was asked."""

    ObjectName = "AcDbText"

    def __init__(self, value: str, mangles: str | None = None, sticky: bool = False) -> None:
        self._value, self._mangles, self._sticky = value, mangles, sticky

    @property
    def TextString(self) -> str:
        return self._value

    @TextString.setter
    def TextString(self, value: str) -> None:
        if value == self._mangles:
            self._value = "something else"
        elif not (self._sticky and self._value == "something else"):
            self._value = value


def replacing(text: Text) -> list[dict]:
    made = adapter()
    made._handle_to_object = lambda handle: text
    return made.set_text_values([{"handle": "T1", "old": "Room 1", "new": "Room 2"}])


def test_a_text_is_replaced_and_read_back() -> None:
    text = Text("Room 1")
    assert replacing(text) == [{"handle": "T1", "success": True}]
    assert text.TextString == "Room 2"


def test_a_replacement_that_reads_back_differently_is_undone() -> None:
    text = Text("Room 1", mangles="Room 2")
    outcome = replacing(text)[0]
    assert outcome["success"] is False and "put back" in outcome["error"]
    assert text.TextString == "Room 1"


def test_a_replacement_that_cannot_be_undone_says_what_the_text_shows_now() -> None:
    text = Text("Room 1", mangles="Room 2", sticky=True)
    outcome = replacing(text)[0]
    assert outcome["success"] is False and "something else" in outcome["error"] and "by hand" in outcome["error"]


# --- legend sample symbols ---------------------------------------------------------------


class Sample:
    Handle = "S1"

    def __init__(self, refuses_layer: bool) -> None:
        self._refuses, self.deleted, self.layer = refuses_layer, False, "0"

    @property
    def Layer(self) -> str:
        return self.layer

    @Layer.setter
    def Layer(self, value: str) -> None:
        if self._refuses:
            raise RuntimeError("layer is locked")
        self.layer = value

    def Delete(self) -> None:
        self.deleted = True


class Space:
    def __init__(self, sample: Sample) -> None:
        self.sample = sample

    def InsertBlock(self, *_arguments: object) -> Sample:
        return self.sample


def test_a_sample_symbol_is_placed_on_the_legend_layer() -> None:
    sample = Sample(refuses_layer=False)
    assert adapter()._place_sample(Space(sample), (0, 0, 0), "LUM", 1.0, "LEGEND") is sample
    assert sample.layer == "LEGEND" and not sample.deleted


def test_a_sample_symbol_that_cannot_go_on_the_legend_layer_is_removed_again() -> None:
    sample = Sample(refuses_layer=True)
    with pytest.raises(RuntimeError):
        adapter()._place_sample(Space(sample), (0, 0, 0), "LUM", 1.0, "LEGEND")
    assert sample.deleted
