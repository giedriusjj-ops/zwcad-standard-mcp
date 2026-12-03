"""Where every block reference really is, including references inside other blocks.

The adapters supply plain data (``Reference`` and ``Definition``); everything
here is arithmetic on that data, so it is tested without ZWCAD.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from zwcad_standard_mcp.geometry import Affine, Point

_LAYER_ZERO = "0"


@dataclass(frozen=True)
class Reference:
    """One block reference as drawn: in a layout, or inside a block definition."""

    handle: str
    name: str
    layer: str
    insertion: Point = (0.0, 0.0, 0.0)
    scale: Point = (1.0, 1.0, 1.0)
    rotation: float = 0.0
    normal: Point = (0.0, 0.0, 1.0)
    layout: str = "Model"
    is_array: bool = False
    # (TAG, value) pairs; None when attributes were not read.
    attributes: tuple[tuple[str, str], ...] | None = None


@dataclass(frozen=True)
class Definition:
    """A block definition: its base point and the block references drawn inside it."""

    name: str
    origin: Point = (0.0, 0.0, 0.0)
    is_xref: bool = False
    references: tuple[Reference, ...] = ()


@dataclass(frozen=True)
class Placement:
    """One visible occurrence of a block, with its real position in the drawing."""

    block_name: str
    position: Point
    rotation: float
    mirrored: bool
    scale: float | None
    layer: str
    effective_layer: str
    containers: tuple[str, ...]
    handles: tuple[str, ...]
    layout: str
    in_xref: bool
    # Maps the block definition's own coordinates to where this occurrence shows them.
    transform: Affine = Affine()
    # (TAG, value) pairs of this reference; None when attributes were not read.
    attributes: tuple[tuple[str, str], ...] | None = None
    # Layer of each container reference, outermost first (same order as ``containers``).
    container_layers: tuple[str, ...] = ()

    @property
    def depth(self) -> int:
        return len(self.containers)

    @property
    def key(self) -> str:
        """Identifies this occurrence: the handles from the top-level reference down to it."""
        return "/".join(self.handles)


def pattern_matcher(patterns: Iterable[str] | None) -> Callable[[str], bool]:
    """Matcher for block names: true when any pattern fits; no patterns means every name.

    Letter case is ignored; ``*`` and ``?`` are the only wildcards.
    """
    compiled = [
        re.compile(
            "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern.strip()),
            re.IGNORECASE | re.DOTALL,
        )
        for pattern in (patterns or [])
        if pattern and pattern.strip()
    ]
    if not compiled:
        return lambda _name: True
    return lambda name: any(regex.fullmatch(name) is not None for regex in compiled)


def relevant_blocks(children: Mapping[str, Iterable[str]], wanted: Callable[[str], bool]) -> set[str]:
    """The wanted block names plus every block that contains one, at any depth.

    ``children`` maps a block name to the names of the blocks referenced inside it.
    """
    parents: dict[str, set[str]] = {}
    spelling: dict[str, str] = {}
    for container, inner in children.items():
        spelling.setdefault(container.lower(), container)
        for child in inner:
            spelling.setdefault(child.lower(), child)
            parents.setdefault(child.lower(), set()).add(container.lower())
    found = {key for key, name in spelling.items() if wanted(name)}
    queue = list(found)
    while queue:
        for parent in parents.get(queue.pop(), ()):
            if parent not in found:
                found.add(parent)
                queue.append(parent)
    return {spelling[key] for key in found}


def _effective_layer(own_layer: str, container_layers: tuple[str, ...]) -> str:
    """Layer a symbol is shown on: objects on layer 0 take the layer of the reference that holds them."""
    if own_layer != _LAYER_ZERO:
        return own_layer
    for layer in reversed(container_layers):
        if layer != _LAYER_ZERO:
            return layer
    return _LAYER_ZERO


def expand_placements(
    top: Iterable[Reference],
    definitions: Mapping[str, Definition],
    wanted: Callable[[str], bool],
) -> tuple[list[Placement], list[dict]]:
    """Every occurrence of the wanted blocks, and what could not be expanded.

    ``top`` holds the references placed directly in the drawing. Each one is
    followed into its definition, and that definition's references into theirs,
    carrying position, rotation, scale and mirroring along. The second result
    lists block arrays (the array and what it holds are counted once, as its
    first copy; the other rows and columns are not) and circular definitions
    (cut off).
    """
    by_name = {name.lower(): definition for name, definition in definitions.items()}
    placements: list[Placement] = []
    not_expanded: list[dict] = []

    def visit(
        reference: Reference,
        parent: Affine,
        containers: tuple[str, ...],
        handles: tuple[str, ...],
        container_layers: tuple[str, ...],
        layout: str,
        in_xref: bool,
    ) -> None:
        definition = by_name.get(reference.name.lower())
        base = definition.origin if definition is not None else (0.0, 0.0, 0.0)
        own = parent.then(
            Affine.insert(reference.insertion, reference.scale, reference.rotation, reference.normal, base)
        )
        chain = (*handles, reference.handle)
        if wanted(reference.name):
            placements.append(
                Placement(
                    block_name=definition.name if definition is not None else reference.name,
                    position=parent.apply(reference.insertion),
                    rotation=own.x_axis_angle,
                    mirrored=own.mirrored,
                    scale=own.uniform_scale,
                    layer=reference.layer,
                    effective_layer=_effective_layer(reference.layer, container_layers),
                    containers=containers,
                    handles=chain,
                    layout=layout,
                    in_xref=in_xref,
                    transform=own,
                    attributes=reference.attributes,
                    container_layers=container_layers,
                )
            )
        if reference.is_array:
            # Only the first copy of an array can be located; it is followed like a single reference.
            not_expanded.append({"handle": reference.handle, "block_name": reference.name, "reason": "array"})
        if definition is None:
            return
        if any(name.lower() == definition.name.lower() for name in containers):
            not_expanded.append({"handle": reference.handle, "block_name": definition.name, "reason": "circular"})
            return
        for child in definition.references:
            visit(
                child,
                own,
                (*containers, definition.name),
                chain,
                (*container_layers, reference.layer),
                layout,
                in_xref or definition.is_xref,
            )

    for reference in top:
        visit(reference, Affine.identity(), (), (), (), reference.layout, False)
    return placements, not_expanded
