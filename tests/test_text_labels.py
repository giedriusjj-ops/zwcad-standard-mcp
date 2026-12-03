"""Reading and replacing label text without damaging its formatting codes."""

from __future__ import annotations

import pytest

from zwcad_standard_mcp.text_labels import multiline_code, plan_replacement, text_matches, visible_text


def test_alignment_code_is_not_part_of_the_visible_text() -> None:
    assert visible_text(r"\A1;1-2", "mtext") == "1-2"


def test_font_group_is_not_part_of_the_visible_text() -> None:
    assert visible_text(r"{\fArial Narrow|b1|i0|c186|p34;Not hotel premises}", "mtext") == "Not hotel premises"


def test_height_colour_and_paragraph_codes_are_dropped() -> None:
    assert visible_text(r"\pxql;Gipso kartono pertvara", "mtext") == "Gipso kartono pertvara"
    assert visible_text(r"{\fArial|b1;\C7;RESIDENTIAL}", "mtext") == "RESIDENTIAL"
    assert visible_text(r"EI\H0.5385x;2\H1.857x; 60", "mtext") == "EI2 60"
    assert visible_text(r"\LUnderlined\l and \Oover\o", "mtext") == "Underlined and over"


def test_paragraph_break_becomes_a_line_break() -> None:
    assert visible_text(r"KING BED\P54.62 m²", "mtext") == "KING BED\n54.62 m²"


def test_escaped_characters_are_shown_as_typed() -> None:
    assert visible_text(r"C:\\Temp \{draft\}", "mtext") == r"C:\Temp {draft}"
    assert visible_text(r"a\~b", "mtext") == "a b"
    assert visible_text(r"\U+0161viestuvas", "mtext") == "šviestuvas"


def test_stacked_text_is_read_in_one_line() -> None:
    assert visible_text(r"Administracinė{\H0.7x;\S^BN;}", "mtext") == "AdministracinėBN"
    assert visible_text(r"\S1/2;", "mtext") == "1/2"


def test_single_line_text_keeps_backslashes_and_drops_underline_toggles() -> None:
    assert visible_text(r"h=1.4", "text") == "h=1.4"
    assert visible_text(r"A\P1", "text") == r"A\P1"
    assert visible_text("%%uCircuit 1%%u", "text") == "Circuit 1"
    assert visible_text("%%UTitle", "attribute") == "Title"


def test_whole_match_replaces_only_an_identical_label() -> None:
    pairs = [("1-2", "9-2")]
    assert plan_replacement(r"\A1;1-2", "mtext", pairs) == (r"\A1;9-2", "replaced")
    assert plan_replacement(r"\A1;11-2", "mtext", pairs) == (None, "no_match")
    assert plan_replacement(r"\A1;1-25", "mtext", pairs) == (None, "no_match")


def test_whole_match_ignores_spaces_around_the_label_and_keeps_them() -> None:
    assert plan_replacement(" 1-2 ", "text", [("1-2", "9-2")]) == (" 9-2 ", "replaced")


def test_contains_match_replaces_every_occurrence() -> None:
    result = plan_replacement("gr. 1-2 ir 1-2a", "text", [("1-2", "9-2")], match="contains")
    assert result == ("gr. 9-2 ir 9-2a", "replaced")


def test_pairs_are_applied_together_so_two_labels_can_swap() -> None:
    pairs = [("1-1", "1-2"), ("1-2", "1-1")]
    assert plan_replacement(r"\A1;1-1", "mtext", pairs) == (r"\A1;1-2", "replaced")
    assert plan_replacement(r"\A1;1-2", "mtext", pairs) == (r"\A1;1-1", "replaced")
    assert plan_replacement("1-1 / 1-2", "text", pairs, match="contains") == ("1-2 / 1-1", "replaced")


def test_longer_text_wins_when_two_patterns_start_at_the_same_place() -> None:
    pairs = [("1-2", "X"), ("1-25", "Y")]
    assert plan_replacement("1-25", "text", pairs, match="contains") == ("Y", "replaced")


def test_text_inside_a_font_group_keeps_the_group() -> None:
    raw = r"{\fArial Narrow|b1|i0|c186|p34;H}"
    assert plan_replacement(raw, "mtext", [("H", "K")]) == (r"{\fArial Narrow|b1|i0|c186|p34;K}", "replaced")


def test_match_interrupted_by_a_formatting_code_is_skipped() -> None:
    raw = r"EI\H0.5385x;2\H1.857x; 60"
    assert plan_replacement(raw, "mtext", [("EI2", "EI3")], match="contains") == (None, "skipped_formatting")
    # A match that lies between the codes is fine.
    assert plan_replacement(raw, "mtext", [("60", "90")], match="contains") == (r"EI\H0.5385x;2\H1.857x; 90", "replaced")


def test_nothing_is_changed_when_one_of_several_matches_is_interrupted() -> None:
    raw = r"AB \LA\lB"
    assert plan_replacement(raw, "mtext", [("AB", "X")], match="contains") == (None, "skipped_formatting")


def test_lithuanian_letters_survive() -> None:
    raw = r"\A1;Šviestuvas ąčęėįšųūž 1"
    assert plan_replacement(raw, "mtext", [("Šviestuvas ąčęėįšųūž 1", "Šviestuvas ĄČĘ 2")]) == (
        r"\A1;Šviestuvas ĄČĘ 2",
        "replaced",
    )


def test_letter_case_matters_unless_told_otherwise() -> None:
    assert plan_replacement("King Bed", "text", [("KING BED", "TWIN")]) == (None, "no_match")
    assert plan_replacement("King Bed", "text", [("KING BED", "TWIN")], case_sensitive=False) == ("TWIN", "replaced")


def test_escaped_backslash_stays_escaped_and_new_text_is_escaped() -> None:
    assert plan_replacement(r"C:\\Temp 1-2", "mtext", [("1-2", "9-2")], match="contains") == (
        r"C:\\Temp 9-2",
        "replaced",
    )
    assert plan_replacement("1-2", "mtext", [("1-2", r"a\b {c}")]) == (r"a\\b \{c\}", "replaced")
    assert plan_replacement("1-2", "text", [("1-2", r"a\b {c}")]) == (r"a\b {c}", "replaced")


def test_leader_text_is_handled_like_multiline_text() -> None:
    assert plan_replacement(r" El. išvadas\PLED", "mleader", [("LED", "RGB")], match="contains") == (
        r" El. išvadas\PRGB",
        "replaced",
    )


def test_identical_replacement_counts_as_no_change() -> None:
    assert plan_replacement("1-2", "text", [("1-2", "1-2")]) == (None, "no_match")


def test_empty_search_text_is_rejected() -> None:
    with pytest.raises(ValueError):
        plan_replacement("abc", "text", [("", "x")])
    with pytest.raises(ValueError):
        plan_replacement("abc", "text", [("a", "x")], match="fuzzy")


# --- text_matches -----------------------------------------------------------------------


def test_whole_match_compares_the_entire_visible_label() -> None:
    assert text_matches(r"\A1;1-2", "mtext", "1-2") is True
    assert text_matches("  1-2 ", "text", "1-2") is True
    assert text_matches("11-2", "text", "1-2") is False
    assert text_matches("1-25", "text", "1-2") is False


def test_contains_match_finds_the_text_anywhere() -> None:
    assert text_matches("11-2", "text", "1-2", match="contains") is True
    assert text_matches(r"{\fArial|b1;Circuit 1-2}", "mtext", "1-2", match="contains") is True
    assert text_matches("1-3", "text", "1-2", match="contains") is False


def test_matching_can_ignore_letter_case() -> None:
    assert text_matches("K1", "text", "k1") is False
    assert text_matches("K1", "text", "k1", case_sensitive=False) is True
    assert text_matches("Šviestuvas", "text", "ŠVIESTUVAS", case_sensitive=False) is True


def test_formatting_codes_are_never_matched() -> None:
    assert text_matches(r"\A1;101", "mtext", "A1", match="contains") is False
    assert text_matches(r"{\fArial|b1;H}", "mtext", "Arial", match="contains") is False


def test_matching_refuses_an_empty_search_or_unknown_mode() -> None:
    with pytest.raises(ValueError):
        text_matches("abc", "text", "")
    with pytest.raises(ValueError):
        text_matches("abc", "text", "a", match="starts")


@pytest.mark.parametrize("plain", ["392 - LIGHT", r"A\B", "{x}", r"\P is not a line break", "two\nlines", "Šviestuvas 60°"])
def test_plain_text_written_as_multiline_code_is_shown_as_typed(plain: str) -> None:
    assert visible_text(multiline_code(plain), "mtext") == plain


def test_multiline_code_leaves_ordinary_text_alone() -> None:
    assert multiline_code("392 - LIGHT") == "392 - LIGHT"
