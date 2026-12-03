"""Folder allowlist applied to every filesystem path a tool receives.

Tool arguments come from the calling model, which may be steered by text inside
a drawing. Paths are therefore confined to folders the operator listed in
``ZWCAD_MCP_ALLOWED_DIRS``. With no folders configured, every path-taking tool
is refused.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path

from zwcad_standard_mcp.errors import PathNotAllowedError, ValidationError

CAD_EXTENSIONS = frozenset({".dwg", ".dxf", ".dwt"})

_EXTENSION_RE = re.compile(r"[A-Za-z0-9]{1,8}")
_BLOCK_NAME_FORBIDDEN = set('<>/\\":;?*|,=`')


def _is_within(child: Path, root: Path) -> bool:
    child_text = os.path.normcase(str(child))
    root_text = os.path.normcase(str(root))
    try:
        return os.path.commonpath([child_text, root_text]) == root_text
    except ValueError:  # different drives, or mixed absolute/relative
        return False


class PathPolicy:
    def __init__(self, allowed_dirs: Iterable[str]) -> None:
        roots: list[tuple[Path, Path]] = []
        for raw in allowed_dirs:
            root = Path(raw).expanduser()
            if not root.is_absolute():
                raise ValueError(
                    f"ZWCAD_MCP_ALLOWED_DIRS entries must be absolute paths: {raw!r}"
                )
            lexical = Path(os.path.abspath(root))
            # The operator's own configuration is trusted, so resolving it
            # (which may follow junctions or mapped drives) is fine here.
            roots.append((lexical, lexical.resolve()))
        self._roots = roots

    @property
    def roots(self) -> list[str]:
        return [str(resolved) for _, resolved in self._roots]

    def check(self, raw: str | os.PathLike[str] | None, label: str = "path") -> Path:
        """Return the resolved path, or raise if it is outside the allowlist."""
        if not self._roots:
            raise PathNotAllowedError(
                "File access is disabled because no folders are allowed. Set "
                "ZWCAD_MCP_ALLOWED_DIRS in the server environment to a "
                f"'{os.pathsep}'-separated list of folders."
            )
        text = str(raw).strip() if raw is not None else ""
        if not text or "\x00" in text:
            raise ValidationError(f"{label} is empty or invalid.")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            raise ValidationError(f"{label} must be an absolute path: {text}")

        # Step 1 is purely textual. A path that is not even written as being
        # inside an allowed folder is refused before the filesystem is touched,
        # so a UNC path such as \\host\share never causes a network connection.
        lexical = Path(os.path.abspath(candidate))
        if not any(
            _is_within(lexical, lex) or _is_within(lexical, resolved)
            for lex, resolved in self._roots
        ):
            raise PathNotAllowedError(self._refusal(label, text))

        # Step 2 follows symlinks and junctions, so a link inside an allowed
        # folder cannot be used to reach a location outside it.
        resolved_candidate = lexical.resolve()
        if not any(_is_within(resolved_candidate, resolved) for _, resolved in self._roots):
            raise PathNotAllowedError(self._refusal(label, text))
        return resolved_candidate

    def check_cad_file(self, raw: str | os.PathLike[str] | None, label: str = "path") -> Path:
        path = self.check(raw, label)
        if path.suffix.lower() not in CAD_EXTENSIONS:
            raise ValidationError(
                f"{label} must end in one of {', '.join(sorted(CAD_EXTENSIONS))}: {path.name}"
            )
        return path

    @staticmethod
    def _refusal(label: str, text: str) -> str:
        return (
            f"{label} is outside the folders allowed by ZWCAD_MCP_ALLOWED_DIRS: {text}"
        )


def safe_extension(extension: str, label: str = "extension") -> str:
    """Return a bare file extension, refusing anything that could alter a path."""
    text = str(extension).strip().lstrip(".")
    if not _EXTENSION_RE.fullmatch(text):
        raise ValidationError(f"{label} must be 1-8 letters or digits: {extension!r}")
    return text


def check_block_name(name: object, label: str = "block name") -> str:
    """Refuse block names that ZWCAD could interpret as a file path to load."""
    text = str(name).strip()
    if not text or any(ch in _BLOCK_NAME_FORBIDDEN for ch in text):
        raise ValidationError(
            f"{label} must be the name of an existing block definition, not a file path: {name!r}"
        )
    return text
