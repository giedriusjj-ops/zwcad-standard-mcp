"""Label text: what is visible, and replacing it without touching formatting codes.

Multiline text stores formatting inside the string (``\\A1;`` alignment,
``{\\fArial|b1;...}`` font groups, ``\\H0.7x;`` height, ``\\P`` paragraph break
and so on). Searching the raw string would hit those codes, and writing a new
string carelessly would destroy them, so the text is split into pieces that are
either formatting or visible characters, and only visible characters change.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

MULTILINE_KINDS = frozenset({"mtext", "mleader"})
_CODES_WITH_ARGUMENT = frozenset("ACcFfHQTWp")
_TOGGLE_CODES = frozenset("LlOoKk")
_LINE_BREAK_CODES = frozenset("PNX")
_UNICODE = re.compile(r"\\U\+([0-9A-Fa-f]{4})")
_SINGLE_LINE_TOGGLE = re.compile(r"%%[uUoO]")


@dataclass(frozen=True)
class _Piece:
    raw: str
    visible: str
    editable: bool  # True for ordinary characters, False for formatting


def _multiline_pieces(raw: str) -> list[_Piece]:
    pieces: list[_Piece] = []
    index, length = 0, len(raw)
    while index < length:
        char = raw[index]
        if char in "{}":
            pieces.append(_Piece(char, "", False))
            index += 1
            continue
        if char != "\\" or index + 1 >= length:
            pieces.append(_Piece(char, char, True))
            index += 1
            continue
        code = raw[index + 1]
        if code in "\\{}":
            pieces.append(_Piece(raw[index : index + 2], code, True))
            index += 2
        elif code == "~":
            pieces.append(_Piece(raw[index : index + 2], " ", True))
            index += 2
        elif code in _LINE_BREAK_CODES:
            pieces.append(_Piece(raw[index : index + 2], "\n", False))
            index += 2
        elif code in _TOGGLE_CODES:
            pieces.append(_Piece(raw[index : index + 2], "", False))
            index += 2
        elif code == "U" and (match := _UNICODE.match(raw, index)):
            pieces.append(_Piece(match.group(0), chr(int(match.group(1), 16)), True))
            index = match.end()
        elif code == "S":
            end = raw.find(";", index)
            end = length - 1 if end == -1 else end
            parts = [part for part in re.split(r"[\^#/]", raw[index + 2 : end]) if part]
            pieces.append(_Piece(raw[index : end + 1], "/".join(parts), False))
            index = end + 1
        elif code in _CODES_WITH_ARGUMENT:
            end = raw.find(";", index)
            end = length - 1 if end == -1 else end
            pieces.append(_Piece(raw[index : end + 1], "", False))
            index = end + 1
        else:
            pieces.append(_Piece(char, char, True))
            index += 1
    return pieces


def _single_line_pieces(raw: str) -> list[_Piece]:
    pieces: list[_Piece] = []
    index = 0
    for match in _SINGLE_LINE_TOGGLE.finditer(raw):
        pieces.extend(_Piece(char, char, True) for char in raw[index : match.start()])
        pieces.append(_Piece(match.group(0), "", False))
        index = match.end()
    pieces.extend(_Piece(char, char, True) for char in raw[index:])
    return pieces


def _pieces(raw: str, kind: str) -> list[_Piece]:
    return _multiline_pieces(raw) if kind in MULTILINE_KINDS else _single_line_pieces(raw)


def visible_text(raw: str, kind: str) -> str:
    """The text as it reads on screen. ``kind`` is text, mtext, mleader or attribute."""
    return "".join(piece.visible for piece in _pieces(raw or "", kind))


def text_matches(raw: str, kind: str, text: str, match: str = "whole", case_sensitive: bool = True) -> bool:
    """Whether a label shows ``text``: as the whole label (spaces around it ignored) or anywhere in it."""
    if match not in {"whole", "contains"}:
        raise ValueError("match must be 'whole' or 'contains'")
    if not text or not text.strip():
        raise ValueError("search text must not be empty")
    visible = visible_text(raw, kind)
    wanted = text if match == "contains" else text.strip()
    if not case_sensitive:
        visible, wanted = visible.casefold(), wanted.casefold()
    return wanted in visible if match == "contains" else visible.strip() == wanted


def _escape(text: str, kind: str) -> str:
    if kind not in MULTILINE_KINDS:
        return text
    return (
        text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\r\n", "\\P").replace("\n", "\\P")
    )


def multiline_code(text: str) -> str:
    """Plain text written so that multiline text, or a table cell, shows it exactly as typed."""
    return _escape(text, "mtext")


def plan_replacement(
    raw: str,
    kind: str,
    pairs: Sequence[tuple[str, str]],
    match: str = "whole",
    case_sensitive: bool = True,
) -> tuple[str | None, str]:
    """New raw text for one label, or why it stays as it is.

    All pairs are applied in one pass over the visible text, so two labels can
    swap. ``match`` is ``whole`` (the entire label, ignoring spaces around it)
    or ``contains``. Returns ``(new_raw, "replaced")``, ``(None, "no_match")``
    or ``(None, "skipped_formatting")`` when a match is interrupted by a
    formatting code; in that case nothing in the label is changed.
    """
    if match not in {"whole", "contains"}:
        raise ValueError("match must be 'whole' or 'contains'")
    if any(not find for find, _replacement in pairs):
        raise ValueError("search text must not be empty")
    pieces = _pieces(raw or "", kind)
    # Position of every visible character: which piece it comes from.
    owners = [index for index, piece in enumerate(pieces) for _ in piece.visible]
    visible = "".join(piece.visible for piece in pieces)

    flags = 0 if case_sensitive else re.IGNORECASE

    def fold(text: str) -> str:
        return text if case_sensitive else text.casefold()

    replacements = {fold(find): replacement for find, replacement in reversed(list(pairs))}
    spans: list[tuple[int, int, str]] = []
    if match == "whole":
        stripped = visible.strip()
        if stripped and fold(stripped) in replacements:
            start = visible.index(stripped)
            spans.append((start, start + len(stripped), replacements[fold(stripped)]))
    else:
        alternatives = sorted({find for find, _replacement in pairs}, key=len, reverse=True)
        pattern = re.compile("|".join(re.escape(find) for find in alternatives), flags)
        spans.extend(
            (found.start(), found.end(), replacements[fold(found.group(0))]) for found in pattern.finditer(visible)
        )
    if not spans:
        return None, "no_match"

    edits: list[tuple[int, int, str]] = []  # first piece, last piece, replacement
    for start, end, replacement in spans:
        first, last = owners[start], owners[end - 1]
        if any(not pieces[index].editable for index in range(first, last + 1)):
            return None, "skipped_formatting"
        edits.append((first, last, replacement))

    rebuilt: list[str] = []
    position = 0
    for first, last, replacement in edits:
        rebuilt.extend(piece.raw for piece in pieces[position:first])
        rebuilt.append(_escape(replacement, kind))
        position = last + 1
    rebuilt.extend(piece.raw for piece in pieces[position:])
    new_raw = "".join(rebuilt)
    if new_raw == (raw or ""):
        return None, "no_match"
    return new_raw, "replaced"
