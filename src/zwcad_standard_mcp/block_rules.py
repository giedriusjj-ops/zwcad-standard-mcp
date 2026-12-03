"""Rule checks on placed symbols: wrong layer, duplicates, wrong scale, hidden.

Works on the placements the engine produces, so every check sees symbols
inside other blocks at their real position and on the layer they are shown on.
No ZWCAD needed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from zwcad_standard_mcp.placements import Placement, pattern_matcher

RULE_TYPES = ("layer", "duplicates", "scale", "hidden")
_OPTIONS = {"layer": {"layers"}, "duplicates": {"tolerance"}, "scale": {"allow_mirrored"}, "hidden": set()}
_SCALE_TOLERANCE = 1e-6
_LAYER_ZERO = "0"
FIX_OWN_LAYER = "change the symbol's layer"
FIX_CONTAINER = "move the container"


def normalize_rules(rules: Sequence[Any]) -> list[dict[str, Any]]:
    """Rules with defaults filled in. Raises ValueError naming the rule (counted from 1)."""
    if not rules:
        raise ValueError("rules must hold at least one rule, for example {'type': 'duplicates'}.")
    normalized = []
    for number, rule in enumerate(rules, start=1):
        if not isinstance(rule, Mapping):
            raise ValueError(f"rule {number} must be an object with a type, one of: {', '.join(RULE_TYPES)}.")
        kind = str(rule.get("type") or "").strip().lower()
        if kind not in RULE_TYPES:
            raise ValueError(f"rule {number}: type must be one of {', '.join(RULE_TYPES)}, not {rule.get('type')!r}.")
        unknown = set(rule) - {"type", "name_pattern"} - _OPTIONS[kind]
        if unknown:
            raise ValueError(f"rule {number} ({kind}) does not know: {', '.join(sorted(map(str, unknown)))}.")
        result: dict[str, Any] = {"type": kind, "name_pattern": str(rule.get("name_pattern") or "*").strip() or "*"}
        if kind == "layer":
            layers = rule.get("layers")
            if isinstance(layers, str):
                layers = [layers]
            cleaned = [str(item).strip() for item in (layers or []) if str(item).strip()]
            if not cleaned:
                raise ValueError(f"rule {number} (layer) needs layers: the layer names the blocks may be on.")
            result["layers"] = cleaned
        elif kind == "duplicates":
            tolerance = rule.get("tolerance", 1.0)
            if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance < 0:
                raise ValueError(f"rule {number} (duplicates): tolerance must be a number that is not negative.")
            result["tolerance"] = float(tolerance)
        elif kind == "scale":
            result["allow_mirrored"] = bool(rule.get("allow_mirrored", True))
        normalized.append(result)
    return normalized


def _violation(number: int, kind: str, placement: Placement, detail: str, **extra: Any) -> dict[str, Any]:
    return {
        "rule": number,
        "type": kind,
        "block_name": placement.block_name,
        "handle": placement.handles[-1],
        "path": placement.key,
        "position": list(placement.position),
        "layer": placement.layer,
        "effective_layer": placement.effective_layer,
        "containers": list(placement.containers),
        "detail": detail,
        **extra,
    }


def _check_layer(number: int, rule: dict, placements: Sequence[Placement]) -> list[dict]:
    allowed = pattern_matcher(rule["layers"])
    found = []
    for placement in placements:
        if allowed(placement.effective_layer):
            continue
        # A nested symbol on layer 0 only shows the layer of the block that holds it.
        through_container = placement.depth > 0 and placement.layer == _LAYER_ZERO
        found.append(
            _violation(
                number,
                "layer",
                placement,
                f"shown on layer {placement.effective_layer}, expected {' or '.join(rule['layers'])}",
                fix=FIX_CONTAINER if through_container else FIX_OWN_LAYER,
            )
        )
    return found


def _check_duplicates(number: int, rule: dict, placements: Sequence[Placement]) -> list[dict]:
    tolerance = rule["tolerance"]
    kept: dict[tuple, list[Placement]] = {}
    found = []
    for placement in placements:
        x, y = placement.position[0], placement.position[1]
        group = (placement.block_name.lower(), placement.layout)
        if tolerance > 0:
            column, row = math.floor(x / tolerance), math.floor(y / tolerance)
            cells = [(group, column + dx, row + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
            home = (group, column, row)
        else:
            cells = [(group, x, y)]
            home = cells[0]
        first = next(
            (
                other
                for cell in cells
                for other in kept.get(cell, ())
                if math.hypot(other.position[0] - x, other.position[1] - y) <= tolerance
            ),
            None,
        )
        if first is None:
            kept.setdefault(home, []).append(placement)
            continue
        found.append(
            _violation(
                number,
                "duplicates",
                placement,
                f"at the same position as {first.key} (within {tolerance:g})",
                duplicate_of=first.key,
            )
        )
    return found


def _check_scale(number: int, rule: dict, placements: Sequence[Placement]) -> list[dict]:
    found = []
    for placement in placements:
        if placement.scale is None:
            detail = "stretched: different scale in X and Y"
        elif abs(placement.scale - 1.0) > _SCALE_TOLERANCE:
            detail = f"scale {placement.scale:g} instead of 1"
        elif placement.mirrored and not rule["allow_mirrored"]:
            detail = "mirrored"
        else:
            continue
        found.append(_violation(number, "scale", placement, detail))
    return found


def _check_hidden(
    number: int, placements: Sequence[Placement], layer_states: Mapping[str, Mapping[str, Any]]
) -> list[dict]:
    def state(layer: str) -> Mapping[str, Any]:
        return layer_states.get(layer.lower(), {})

    found = []
    for placement in placements:
        shown = state(placement.effective_layer)
        frozen_container = next((layer for layer in placement.container_layers if state(layer).get("frozen")), None)
        if shown.get("frozen"):
            detail = f"shown on layer {placement.effective_layer}, which is frozen"
        elif shown.get("on") is False:
            detail = f"shown on layer {placement.effective_layer}, which is off"
        elif frozen_container is not None:
            detail = f"inside a block placed on layer {frozen_container}, which is frozen"
        else:
            continue
        found.append(_violation(number, "hidden", placement, detail))
    return found


def check_rules(
    placements: Sequence[Placement],
    rules: Sequence[dict[str, Any]],
    layer_states: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every violation of ``rules`` (as returned by ``normalize_rules``), rule by rule.

    ``layer_states`` maps a lower-case layer name to ``{"on": bool, "frozen": bool}``.
    Each violation carries the rule's number (from 1), the symbol's handle, its
    path of handles, position, layers and containers, and a plain ``detail``.
    """
    violations: list[dict[str, Any]] = []
    for number, rule in enumerate(rules, start=1):
        matches = pattern_matcher([rule["name_pattern"]])
        subject = [placement for placement in placements if matches(placement.block_name)]
        if rule["type"] == "layer":
            violations += _check_layer(number, rule, subject)
        elif rule["type"] == "duplicates":
            violations += _check_duplicates(number, rule, subject)
        elif rule["type"] == "scale":
            violations += _check_scale(number, rule, subject)
        else:
            violations += _check_hidden(number, subject, layer_states)
    return violations
