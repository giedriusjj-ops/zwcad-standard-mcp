"""Tools for lighting work, built on the real position of every block reference."""

from __future__ import annotations

import math
import time
from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from zwcad_standard_mcp.adapters.base import CadAdapter
from zwcad_standard_mcp.areas import Outline, assign_to_outlines, name_outlines, outline_relations
from zwcad_standard_mcp.block_rules import FIX_CONTAINER, check_rules, normalize_rules
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.errors import ValidationError
from zwcad_standard_mcp.geometry import outline_area, outline_length
from zwcad_standard_mcp.permissions.policy import PermissionLevel
from zwcad_standard_mcp.permissions_bridge import require_permission
from zwcad_standard_mcp.placements import Placement, expand_placements, pattern_matcher
from zwcad_standard_mcp.revision_compare import COUNT_KEYS, compare_placements
from zwcad_standard_mcp.spreadsheet import write_csv, write_xlsx
from zwcad_standard_mcp.text_labels import plan_replacement, text_matches, visible_text

if TYPE_CHECKING:
    from .cad_service import CadService

# INSUNITS value -> (name, metres per drawing unit)
_UNITS_BY_CODE = {1: ("in", 0.0254), 2: ("ft", 0.3048), 4: ("mm", 0.001), 5: ("cm", 0.01), 6: ("m", 1.0), 14: ("dm", 0.1)}
_UNITS_BY_NAME = {name: factor for name, factor in _UNITS_BY_CODE.values()}
_LAYER_ZERO = "0"
# Kinds of text that can name a room: they have a position.
_LABEL_KINDS = frozenset({"text", "mtext", "attribute"})
_TEXT_PLACES = frozenset({"direct", "nested", "all"})
_IN_DRAWING = "(drawing)"
_LAYER_NAME_FORBIDDEN = frozenset('<>/\\":;?*|,=`')
# compare_block_placements: when reading the first drawing took longer than this, the second waits for the next call.
_COMPARE_FIRST_SECONDS = 20.0
_CHANGE_LISTS = ("added", "removed", "moved", "changed", "containers_moved")
# Legend table, in text heights: width per character, padding per column, row height, gap to the drawing.
_LEGEND_CHARACTER, _LEGEND_PADDING, _LEGEND_ROW, _LEGEND_GAP = 1.0, 2.0, 2.0, 4.0
_NOT_READ_YET = (
    "The drawing has not been read to the end yet, so no numbers are shown. "
    "Call the tool again with the same arguments within a few minutes: it continues "
    "from what was already read."
)


def collect_placements(
    adapter: CadAdapter,
    scope: str,
    name_patterns: list[str],
    layer: str | None = None,
    exclude_layers: list[str] | None = None,
    with_attributes: bool = False,
    document: str | None = None,
) -> dict[str, Any]:
    """Every occurrence of the blocks matching ``name_patterns``, nested ones included.

    ``layer`` keeps only symbols shown on that layer and ``exclude_layers``
    (patterns) drops symbols shown on those layers; both test the effective
    layer. Returns ``{"placements", "complete", "not_expanded", "excluded",
    "definitions_scanned"}``. When ``complete`` is false the drawing has not
    been read to the end yet and ``placements`` is empty: call again.
    ``with_attributes`` also reads each matching reference's attribute values.
    ``document`` reads another open drawing instead of the active one.
    ``top_positions`` maps the handle of every top-level reference that was
    read to its insertion point.
    """
    if document is not None:
        sources = adapter.block_placement_sources(scope, name_patterns, with_attributes, document)
    elif with_attributes:
        sources = adapter.block_placement_sources(scope, name_patterns, True)
    else:
        sources = adapter.block_placement_sources(scope, name_patterns)
    result: dict[str, Any] = {
        "placements": [],
        "complete": bool(sources["complete"]),
        "not_expanded": [],
        "excluded": 0,
        "definitions_scanned": int(sources.get("definitions_scanned", 0)),
        "top_positions": {},
    }
    if not result["complete"]:
        return result
    placements, not_expanded = expand_placements(
        sources["top"], sources["definitions"], pattern_matcher(name_patterns)
    )
    is_excluded = pattern_matcher(exclude_layers) if exclude_layers else None
    wanted_layer = layer.lower() if layer else None
    kept: list[Placement] = []
    for placement in placements:
        if is_excluded is not None and is_excluded(placement.effective_layer):
            result["excluded"] += 1
            continue
        if wanted_layer is not None and placement.effective_layer.lower() != wanted_layer:
            continue
        kept.append(placement)
    result["placements"] = kept
    result["top_positions"] = {reference.handle: reference.insertion for reference in sources["top"]}
    result["not_expanded"] = not_expanded
    return result


class _Label(NamedTuple):
    """A text that can name a room, where the drawing shows it."""

    text: str
    position: tuple[float, ...]
    layout: str
    # Handles of the block references that hold it, outermost first; empty when placed directly.
    chain: tuple[str, ...]


def _in_model(layout: str) -> bool:
    return layout.strip().lower() == "model"


def _named(outlines: list[Outline], labels: list[_Label]) -> dict[str, dict]:
    """Outlines are in model space, so only labels shown there can name them."""
    return name_outlines(outlines, [(label.text, label.position) for label in labels if _in_model(label.layout)])


def _owners(placements: list[Placement], outlines: list[Outline]) -> list[str | None]:
    """The outline that holds each symbol; a symbol on a paper layout is in none of them."""
    found = iter(assign_to_outlines([item.position for item in placements if _in_model(item.layout)], outlines))
    return [next(found) if _in_model(item.layout) else None for item in placements]


def _outline_warnings(relations: dict[str, dict]) -> list[str]:
    warnings = []
    twins = sum(1 for entry in relations.values() if entry["duplicate_of"])
    crossing = sum(1 for entry in relations.values() if entry["overlaps"])
    if twins:
        warnings.append(
            f"{twins} outlines are drawn twice on the same spot (see duplicate_of). The twin is left out of the "
            "net total and receives no symbols; delete it in the drawing to be safe."
        )
    if crossing:
        warnings.append(
            f"{crossing} outlines partly overlap another one (see overlaps). The floor they share is part of both "
            "areas, so area totals are too large there; a symbol in the shared part goes to the smaller outline."
        )
    return warnings


def _not_expanded_notes(not_expanded: list[dict]) -> list[str]:
    arrays = sum(1 for item in not_expanded if item.get("reason") == "array")
    circular = len(not_expanded) - arrays
    notes = []
    if arrays:
        notes.append(
            f"{arrays} block arrays (MINSERT) are counted as a single copy each: the other rows and columns of "
            "an array are not counted. Explode the array in ZWCAD to count every copy."
        )
    if circular:
        notes.append(f"{circular} blocks contain themselves and were not followed further.")
    return notes


def _clean(values: list[str] | None) -> list[str]:
    return [value.strip() for value in (values or []) if value and value.strip()]


def _count_by_name(placements: list[Placement]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for placement in placements:
        counts[placement.block_name] = counts.get(placement.block_name, 0) + 1
    return dict(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].lower())))


class LightingService:
    """Quantities, areas, lengths and checks for drawings where a luminaire is a block."""

    def __init__(self, adapter: CadAdapter, settings: Settings, cad: CadService) -> None:
        self.adapter = adapter
        self.settings = settings
        self.cad = cad

    # ------------------------------------------------------------------ helpers

    def _unit(self, unit: str | None) -> tuple[str | None, float | None]:
        """Name of the drawing unit and metres per drawing unit, when known."""
        if unit:
            key = unit.strip().lower()
            if key not in _UNITS_BY_NAME:
                raise ValidationError(f"unit must be one of: {', '.join(sorted(_UNITS_BY_NAME))}")
            return key, _UNITS_BY_NAME[key]
        return _UNITS_BY_CODE.get(self.adapter.drawing_units(), (None, None))

    def _outlines(self, area_layer: str) -> tuple[list[Outline], dict]:
        found = self.adapter.list_outlines(area_layer)
        if not found["outlines"]:
            raise ValidationError(
                f"No closed polylines are placed directly on layer '{area_layer}'. "
                "Outlines must be closed polylines drawn in model space, not inside a block."
            )
        return list(found["outlines"]), found

    def _labels(self, label_layer: str | None, scope: str = "model") -> list[_Label] | None:
        """Texts on ``label_layer`` with their real positions, labels inside blocks included.

        Each label also says which layout it is shown on and which block
        references hold it (an attribute is held by its own reference).
        Returns None when the drawing has not been read to the end yet.
        """
        if not label_layer:
            return []
        found = self.adapter.list_text_objects("all", label_layer, None, scope)
        if not found["complete"]:
            return None
        labels: list[_Label] = []
        inside: dict[str, list[tuple[str, tuple[float, ...], tuple[str, ...]]]] = {}
        for item in found["objects"]:
            if item["kind"] not in _LABEL_KINDS or item.get("position") is None:
                continue
            text = " ".join(visible_text(item["raw"], item["kind"]).split())
            if not text:
                continue
            owner = (str(item["owner"]),) if item.get("owner") else ()
            if item["container"] is None:
                labels.append(_Label(text, tuple(item["position"]), str(item.get("layout") or "Model"), owner))
            else:
                inside.setdefault(str(item["container"]).lower(), []).append((text, tuple(item["position"]), owner))
        if inside:
            located = collect_placements(self.adapter, scope, sorted(inside))
            if not located["complete"]:
                return None
            for placement in located["placements"]:
                for text, position, owner in inside.get(placement.block_name.lower(), ()):
                    labels.append(
                        _Label(text, placement.transform.apply(position), placement.layout, (*placement.handles, *owner))
                    )
        return labels

    @staticmethod
    def _incomplete(extra: dict[str, Any] | None = None) -> dict:
        return {"success": True, "complete": False, "note": _NOT_READ_YET, **(extra or {})}

    @staticmethod
    def _samples(placements: list[Placement], limit: int) -> list[dict]:
        return [
            {
                "block_name": placement.block_name,
                "position": list(placement.position),
                "layer": placement.effective_layer,
                "path": placement.key,
                "layout": placement.layout,
            }
            for placement in placements[:limit]
        ]

    # ------------------------------------------------------------- measure_areas

    def measure_areas(self, area_layer: str, label_layer: str | None = None, unit: str | None = None) -> dict:
        outlines, found = self._outlines(area_layer)
        labels = self._labels(label_layer)
        if labels is None:
            return self._incomplete()
        names = _named(outlines, labels)
        unit_name, metres = self._unit(unit)
        relations = outline_relations(outlines)
        rows = []
        total = net = 0.0
        for outline in sorted(outlines, key=lambda item: (names[item.handle]["label"] or "~", item.handle)):
            relation = relations[outline.handle]
            inside = relation["inside"]
            row: dict[str, Any] = {
                "handle": outline.handle,
                "label": names[outline.handle]["label"],
                "area": outline.area,
                "perimeter": outline.length,
                "inside": inside,
            }
            if relation["duplicate_of"]:
                row["duplicate_of"] = relation["duplicate_of"]
            if relation["overlaps"]:
                row["overlaps"] = relation["overlaps"]
            if names[outline.handle]["label"] is None and names[outline.handle]["candidates"]:
                row["candidates"] = names[outline.handle]["candidates"]
            if metres is not None:
                row["area_m2"] = outline.area * metres * metres
                row["perimeter_m"] = outline.length * metres
            rows.append(row)
            total += outline.area
            if inside is None and not relation["duplicate_of"]:
                net += outline.area
        response: dict[str, Any] = {
            "success": True,
            "complete": True,
            "area_layer": area_layer,
            "drawing_unit": unit_name,
            "count": len(rows),
            "outlines": rows,
            "total_area": total,
            "total_area_without_inner": net,
            "skipped_open_outlines": list(found["open"]),
        }
        if metres is not None:
            response["total_area_m2"] = total * metres * metres
            response["total_area_without_inner_m2"] = net * metres * metres
        if found.get("not_supported"):
            response["not_supported"] = found["not_supported"]
        if unit_name is None:
            response["note"] = "The drawing has no unit set, so areas are in drawing units only. Pass unit to convert."
        warnings = _outline_warnings(relations)
        if warnings:
            response["warnings"] = warnings
        return response

    # ------------------------------------------------------ count_blocks_by_area

    def count_blocks_by_area(
        self,
        name_patterns: list[str],
        area_layer: str | None = None,
        label_layer: str | None = None,
        group_by: str = "outline",
        container_pattern: str | None = None,
        per_copy: bool = False,
        layer: str | None = None,
        exclude_layers: list[str] | None = None,
        scope: str = "model",
        limit: int = 100,
    ) -> dict:
        patterns = _clean(name_patterns)
        if not patterns:
            raise ValidationError("name_patterns must name at least one block, for example ['*LIGHT*'].")
        if group_by not in {"outline", "container"}:
            raise ValidationError("group_by must be 'outline' or 'container'.")
        if group_by == "outline" and not area_layer:
            raise ValidationError("group_by='outline' needs area_layer, the layer the room or zone outlines are on.")
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        outlines: list[Outline] = []
        found: dict[str, Any] = {"open": [], "not_supported": {}}
        if group_by == "outline":
            outlines, found = self._outlines(str(area_layer))

        collected = collect_placements(self.adapter, scope, patterns, layer, _clean(exclude_layers))
        if not collected["complete"]:
            return self._incomplete()
        placements: list[Placement] = collected["placements"]
        labels = self._labels(label_layer, scope)
        if labels is None:
            return self._incomplete()

        warnings: list[str] = []
        if group_by == "outline":
            groups, unassigned, warnings = self._group_by_outline(placements, outlines, labels)
        else:
            groups, unassigned = self._group_by_container(placements, container_pattern, per_copy, labels, scope)
            if groups is None:
                return self._incomplete()

        counted = sum(group["total"] for group in groups) + len(unassigned)
        response: dict[str, Any] = {
            "success": True,
            "complete": True,
            "group_by": group_by,
            "scope": scope,
            "total": len(placements),
            "groups": groups,
            "unassigned": {
                "total": len(unassigned),
                "counts": _count_by_name(unassigned),
                "samples": self._samples(unassigned, safe_limit),
            },
            "reconciles": counted == len(placements),
            "excluded_references": collected["excluded"],
        }
        if group_by == "outline":
            response["skipped_open_outlines"] = list(found["open"])
            if found.get("not_supported"):
                response["not_supported"] = found["not_supported"]
            elsewhere = sum(1 for placement in placements if not _in_model(placement.layout))
            if elsewhere:
                response["not_in_model_space"] = elsewhere
                warnings.append(
                    f"{elsewhere} symbols are drawn on paper layouts. Outlines are in model space, so these symbols "
                    "belong to no outline and are listed under unassigned."
                )
        if collected["not_expanded"]:
            response["not_expanded"] = collected["not_expanded"][:safe_limit]
            warnings.extend(_not_expanded_notes(collected["not_expanded"]))
        if warnings:
            response["warnings"] = warnings
        return response

    def _group_by_outline(
        self, placements: list[Placement], outlines: list[Outline], labels: list[_Label]
    ) -> tuple[list[dict], list[Placement], list[str]]:
        names = _named(outlines, labels)
        relations = outline_relations(outlines)
        _unit_name, metres = self._unit(None)
        owners = _owners(placements, outlines)
        members: dict[str, list[Placement]] = {outline.handle: [] for outline in outlines}
        unassigned: list[Placement] = []
        for placement, owner in zip(placements, owners):
            (members[owner] if owner is not None else unassigned).append(placement)
        groups = []
        for outline in outlines:
            group: dict[str, Any] = {
                "area": outline.handle,
                "label": names[outline.handle]["label"],
                "total": len(members[outline.handle]),
                "counts": _count_by_name(members[outline.handle]),
            }
            if names[outline.handle]["label"] is None and names[outline.handle]["candidates"]:
                group["candidates"] = names[outline.handle]["candidates"]
            if metres is not None:
                group["area_m2"] = outline.area * metres * metres
            if relations[outline.handle]["duplicate_of"]:
                group["duplicate_of"] = relations[outline.handle]["duplicate_of"]
            if relations[outline.handle]["overlaps"]:
                group["overlaps"] = relations[outline.handle]["overlaps"]
            groups.append(group)
        groups.sort(key=lambda group: (group["label"] or "~", group["area"]))
        return groups, unassigned, _outline_warnings(relations)

    def _group_by_container(
        self,
        placements: list[Placement],
        container_pattern: str | None,
        per_copy: bool,
        labels: list[_Label],
        scope: str,
    ) -> tuple[list[dict] | None, list[Placement]]:
        is_room = pattern_matcher([container_pattern]) if container_pattern and container_pattern.strip() else None
        by_block: dict[str, list[Placement]] = {}
        by_copy: dict[str, list[Placement]] = {}
        block_of_copy: dict[str, str] = {}
        unassigned: list[Placement] = []
        for placement in placements:
            index = None
            if is_room is None:
                index = len(placement.containers) - 1 if placement.containers else None
            else:
                # The matching block closest to the symbol.
                for position in range(len(placement.containers) - 1, -1, -1):
                    if is_room(placement.containers[position]):
                        index = position
                        break
            if index is None:
                unassigned.append(placement)
                continue
            name = placement.containers[index]
            copy = "/".join(placement.handles[: index + 1])
            by_block.setdefault(name, []).append(placement)
            by_copy.setdefault(copy, []).append(placement)
            block_of_copy[copy] = name

        if not per_copy:
            groups = [
                {
                    "container": name,
                    "copies": len({copy for copy, block in block_of_copy.items() if block == name}),
                    "total": len(members),
                    "counts": _count_by_name(members),
                }
                for name, members in by_block.items()
            ]
            groups.sort(key=lambda group: group["container"].lower())
            return groups, unassigned

        # One group per placed copy, named by the single label that belongs to it. A label drawn
        # inside the copy, or an attribute of it, belongs to it whatever lies around; any other
        # label belongs to the copy whose box it lies in.
        candidates: dict[str, list[str]] = {copy: [] for copy in by_copy}
        loose: list[_Label] = []
        for label in labels:
            owner = None
            for size in range(len(label.chain), 0, -1):
                if "/".join(label.chain[:size]) in by_copy:
                    owner = "/".join(label.chain[:size])
                    break
            if owner is None:
                loose.append(label)
            else:
                candidates[owner].append(label.text)
        copies: dict[str, Placement] = {}
        if by_block:
            located = collect_placements(self.adapter, scope, sorted(by_block))
            if not located["complete"]:
                return None, unassigned
            copies = {placement.key: placement for placement in located["placements"]}
        extents = self.adapter.block_extents(sorted(by_block)) if by_block else {}
        boxes: dict[str, list[Outline]] = {}
        for copy, name in block_of_copy.items():
            placed = copies.get(copy)
            box = next((value for key, value in extents.items() if key.lower() == name.lower()), None)
            if placed is None or box is None:
                continue
            (min_x, min_y), (max_x, max_y) = box
            corners = tuple(
                placed.transform.apply((x, y, 0.0))[:2]
                for x, y in ((min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y))
            )
            boxes.setdefault(placed.layout.lower(), []).append(
                Outline(
                    handle=copy,
                    vertices=corners,
                    bulges=(0.0, 0.0, 0.0, 0.0),
                    area=outline_area(corners),
                    length=outline_length(corners),
                    layer="",
                )
            )
        for layout, layout_boxes in boxes.items():
            here = [(label.text, label.position) for label in loose if label.layout.lower() == layout]
            for copy, entry in name_outlines(layout_boxes, here).items():
                candidates[copy].extend(entry["candidates"])
        groups = []
        for copy, members in by_copy.items():
            placed = copies.get(copy)
            found = candidates[copy]
            group: dict[str, Any] = {
                "copy": copy,
                "container": block_of_copy[copy],
                "label": found[0] if len(found) == 1 else None,
                "position": list(placed.position) if placed is not None else None,
                "total": len(members),
                "counts": _count_by_name(members),
            }
            if len(found) > 1:
                group["candidates"] = found
            groups.append(group)
        groups.sort(key=lambda group: (group["label"] or "~", group["container"].lower(), group["copy"]))
        return groups, unassigned

    # ----------------------------------------------------------- measure_lengths

    def measure_lengths(
        self,
        layer_pattern: str | None = None,
        unit: str | None = None,
        include_nested: bool = True,
        scope: str = "model",
    ) -> dict:
        if scope != "model":
            raise ValidationError(
                "measure_lengths reads model space only, so scope must be 'model'. "
                "Lengths drawn on paper layouts are not measured."
            )
        pattern = layer_pattern.strip() if layer_pattern and layer_pattern.strip() else None
        on_wanted_layer = pattern_matcher([pattern] if pattern else None)
        unit_name, metres = self._unit(unit)

        direct = self.adapter.measure_direct_lengths(pattern)
        if not direct["complete"]:
            return self._incomplete()
        rows: dict[str, dict[str, Any]] = {}

        def row(layer: str) -> dict[str, Any]:
            return rows.setdefault(layer, {"layer": layer, "objects": 0, "direct_length": 0.0, "nested_length": 0.0})

        for layer, entry in direct["layers"].items():
            row(layer)["objects"] += entry["objects"]
            row(layer)["direct_length"] += entry["length"]
        curves: dict[str, int] = dict(direct.get("curves") or {})
        stretched: list[dict] = []
        unreadable: list[str] = []
        not_expanded: list[dict] = []

        if include_nested:
            nested = self.adapter.definition_lengths(scope)
            if not nested["complete"]:
                return self._incomplete()
            definitions = {
                name.lower(): data
                for name, data in nested["definitions"].items()
                if data.get("layers") or data.get("curves")
            }
            # Block names with wildcard characters cannot be asked for by name.
            unreadable = sorted(
                name for name in nested["definitions"] if ("*" in name or "?" in name) and name.lower() in definitions
            )
            askable = sorted(
                name for name in nested["definitions"] if name.lower() in definitions and name not in unreadable
            )
            if askable:
                located = collect_placements(self.adapter, scope, askable)
                if not located["complete"]:
                    return self._incomplete()
                not_expanded = located["not_expanded"]
                for placement in located["placements"]:
                    data = definitions.get(placement.block_name.lower())
                    if data is None:
                        continue

                    def shown_on(layer: str, placement: Placement = placement) -> str:
                        return layer if layer != _LAYER_ZERO else placement.effective_layer

                    wanted = {layer: entry for layer, entry in data.get("layers", {}).items() if on_wanted_layer(shown_on(layer))}
                    if wanted and placement.scale is None:
                        stretched.append({"block_name": placement.block_name, "path": placement.key})
                    elif wanted:
                        for layer, entry in wanted.items():
                            target = row(shown_on(layer))
                            target["objects"] += entry["objects"]
                            target["nested_length"] += entry["length"] * float(placement.scale or 0.0)
                    for layer, count in (data.get("curves") or {}).items():
                        if on_wanted_layer(shown_on(layer)):
                            curves[shown_on(layer)] = curves.get(shown_on(layer), 0) + count

        layers = []
        total = 0.0
        for layer in sorted(rows, key=str.lower):
            entry = rows[layer]
            entry["length"] = entry["direct_length"] + entry["nested_length"]
            if metres is not None:
                entry["length_m"] = entry["length"] * metres
            total += entry["length"]
            layers.append(entry)
        response: dict[str, Any] = {
            "success": True,
            "complete": True,
            "scope": scope,
            "drawing_unit": unit_name,
            "nested_included": include_nested,
            "layers": layers,
            "total_length": total,
            "not_measured": {"curves": curves, "stretched_blocks": stretched, "unreadable_blocks": unreadable},
        }
        arrays = [
            {"handle": item["handle"], "block_name": item["block_name"]}
            for item in not_expanded
            if item.get("reason") == "array"
        ]
        if arrays:
            response["not_measured"]["block_arrays"] = arrays
        if metres is not None:
            response["total_length_m"] = total * metres
        notes = []
        if unit_name is None:
            notes.append("The drawing has no unit set, so lengths are in drawing units only. Pass unit to convert.")
        if not include_nested:
            notes.append("Lines and polylines inside blocks are not included.")
        if curves or stretched or unreadable:
            notes.append(
                "Some geometry was not measured: splines, ellipses, multilines and helixes (curves), copies of "
                "blocks that are stretched or skewed (stretched_blocks), and blocks with internal names "
                "(unreadable_blocks)."
            )
        notes.extend(_not_expanded_notes(not_expanded))
        if notes:
            response["note"] = " ".join(notes)
        return response

    # ----------------------------------------------------- export_block_schedule

    def export_block_schedule(
        self,
        name_patterns: list[str],
        file_path: str,
        by_layer: bool = False,
        area_layer: str | None = None,
        label_layer: str | None = None,
        descriptions: dict[str, str] | None = None,
        split_by_attributes: list[str] | None = None,
        layer: str | None = None,
        exclude_layers: list[str] | None = None,
        scope: str = "model",
        delimiter: str = ";",
        overwrite: bool = False,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        patterns = _clean(name_patterns)
        if not patterns:
            raise ValidationError("name_patterns must name at least one block, for example ['*LIGHT*'].")
        target = self.cad.paths.check(file_path, "file_path")
        kind = target.suffix.lower().lstrip(".")
        if kind not in {"xlsx", "csv"}:
            raise ValidationError("file_path must end in .xlsx or .csv.")
        if delimiter not in {";", ","}:
            raise ValidationError("delimiter must be ';' or ','.")
        if not target.parent.is_dir():
            raise ValidationError(f"The folder does not exist: {target.parent}")
        if target.is_dir():
            raise ValidationError(f"file_path is a folder, not a file: {target}")
        if not dry_run:
            rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="export_block_schedule")
            if rejection:
                return rejection

        tags = list(dict.fromkeys(tag.upper() for tag in _clean(split_by_attributes)))
        excluded = _clean(exclude_layers)
        outlines: list[Outline] = []
        found: dict[str, Any] = {"open": [], "not_supported": {}}
        if area_layer:
            outlines, found = self._outlines(area_layer)
        collected = collect_placements(self.adapter, scope, patterns, layer, excluded, with_attributes=bool(tags))
        area_labels = self._labels(label_layer, scope) if area_layer and collected["complete"] else []
        if not collected["complete"] or area_labels is None:
            if dry_run:
                return self._incomplete({"dry_run": True})
            return {
                "success": False,
                "code": "INCOMPLETE",
                "complete": False,
                "dry_run": False,
                "error": "Nothing was written. " + _NOT_READ_YET,
            }
        placements: list[Placement] = collected["placements"]

        layer_columns = sorted({placement.effective_layer for placement in placements}, key=str.lower) if by_layer else []
        area_columns: list[tuple[str, str]] = []  # heading, outline handle
        owners: list[str | None] = [None] * len(placements)
        if area_layer:
            names = _named(outlines, area_labels)
            owners = _owners(placements, outlines)
            labelled = [(names[outline.handle]["label"] or outline.handle, outline.handle) for outline in outlines]
            repeated = Counter(label.lower() for label, _handle in labelled)
            area_columns = sorted(
                (
                    (f"{label} ({handle})" if repeated[label.lower()] > 1 else label, handle)
                    for label, handle in labelled
                ),
                key=lambda pair: (pair[0].lower(), pair[1]),
            )
        show_xref = any(placement.in_xref for placement in placements)
        described = {str(name).lower(): str(text) for name, text in (descriptions or {}).items()}

        groups: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
        for placement, owner in zip(placements, owners):
            values: tuple[str, ...] = ()
            if tags:
                own = dict(placement.attributes or ())
                values = tuple(" ".join(visible_text(own.get(tag, ""), "attribute").split()) for tag in tags)
            entry = groups.setdefault(
                (placement.block_name, values),
                {"direct": 0, "nested": 0, "xref": 0, "layers": Counter(), "areas": Counter()},
            )
            entry["direct" if placement.depth == 0 else "nested"] += 1
            entry["xref"] += 1 if placement.in_xref else 0
            entry["layers"][placement.effective_layer] += 1
            entry["areas"][owner] += 1

        columns = ["Block"]
        if descriptions:
            columns.append("Description")
        columns += [*tags, "Direct", "Nested", "Total"]
        text_columns = len(columns) - 3
        if show_xref:
            columns.append("In xref")
        columns += [f"Layer: {name}" for name in layer_columns]
        if area_layer:
            columns += [f"Area: {heading}" for heading, _handle in area_columns] + ["Area: unassigned"]

        rows: list[list[Any]] = []
        for (name, values), entry in sorted(groups.items(), key=lambda item: (item[0][0].lower(), item[0][1])):
            row: list[Any] = [name]
            if descriptions:
                row.append(described.get(name.lower(), ""))
            row += [*values, entry["direct"], entry["nested"], entry["direct"] + entry["nested"]]
            if show_xref:
                row.append(entry["xref"])
            row += [entry["layers"][name_] for name_ in layer_columns]
            if area_layer:
                row += [entry["areas"][handle] for _heading, handle in area_columns] + [entry["areas"][None]]
            rows.append(row)
        totals: list[Any] = ["Total", *[""] * (text_columns - 1)]
        totals += [sum(row[index] for row in rows) for index in range(text_columns, len(columns))]

        document = self.adapter.get_current_document()
        notes = [
            f"Drawing: {document.get('name') or 'unnamed'}",
            f"Date: {datetime.now():%Y-%m-%d}",
            f"Blocks counted: {', '.join(patterns)} (scope: {scope})",
            "Blocks inside other blocks are included; the count is complete.",
        ]
        if layer:
            notes.append(f"Only symbols shown on layer {layer} are counted.")
        if excluded:
            notes.append(
                f"{collected['excluded']} symbols shown on excluded layers ({', '.join(excluded)}) were left out."
            )
        notes.extend(_not_expanded_notes(collected["not_expanded"]))
        if area_layer:
            notes.append(
                f"Areas are the closed polylines on layer {area_layer}; "
                f"{len(found['open'])} open polylines on that layer were skipped."
            )
            elsewhere = sum(1 for placement in placements if not _in_model(placement.layout))
            if elsewhere:
                notes.append(f"{elsewhere} symbols are drawn on paper layouts and are under 'Area: unassigned'.")
            notes.extend(_outline_warnings(outline_relations(outlines)))

        if dry_run:
            limit = self.settings.max_query_results
            response: dict[str, Any] = {
                "success": True,
                "dry_run": True,
                "complete": True,
                "file_path": str(target),
                "format": kind,
                "file_exists": target.exists(),
                "columns": columns,
                "rows": rows[:limit],
                "row_count": len(rows),
                "totals": totals,
                "notes": notes,
                "excluded_references": collected["excluded"],
            }
            if len(rows) > limit:
                response["rows_truncated"] = True
            if response["file_exists"] and not overwrite:
                response["note"] = "The file already exists. It is only replaced when overwrite=true."
            return response

        if target.exists() and not overwrite:
            raise ValidationError(f"The file already exists: {target}. Pass overwrite=true to replace it.")
        table: list[list[Any]] = [columns, *rows, totals, [], *([note] for note in notes)]
        try:
            if kind == "xlsx":
                write_xlsx(target, {"Schedule": table})
            else:
                write_csv(target, table, delimiter)
        except OSError as exc:
            raise ValidationError(
                f"Cannot write {target.name}: {exc}. If the file is open in another program, close it and try again."
            ) from exc
        return {
            "success": True,
            "dry_run": False,
            "complete": True,
            "file_path": str(target),
            "format": kind,
            "rows_written": len(rows),
            "size_bytes": target.stat().st_size,
            "columns": columns,
            "totals": totals,
            "notes": notes,
            "excluded_references": collected["excluded"],
        }

    # --------------------------------------------- check_block_rules, fix_block_layers

    def check_block_rules(self, rules: list[dict], scope: str = "model", limit: int = 200) -> dict:
        try:
            normalized = normalize_rules(rules or [])
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        patterns = list(dict.fromkeys(rule["name_pattern"] for rule in normalized))
        collected = collect_placements(self.adapter, scope, patterns)
        if not collected["complete"]:
            return self._incomplete()
        placements: list[Placement] = collected["placements"]
        states = {
            str(item["name"]).lower(): {"on": bool(item.get("on", True)), "frozen": bool(item.get("frozen", False))}
            for item in self.adapter.list_layers(True)
        }
        violations = check_rules(placements, normalized, states)
        per_rule = Counter(violation["rule"] for violation in violations)
        summary = []
        for number, rule in enumerate(normalized, start=1):
            matches = pattern_matcher([rule["name_pattern"]])
            summary.append(
                {
                    "rule": number,
                    **rule,
                    "checked": sum(1 for placement in placements if matches(placement.block_name)),
                    "violations": per_rule.get(number, 0),
                }
            )
        response: dict[str, Any] = {
            "success": True,
            "complete": True,
            "symbols_checked": len(placements),
            "violation_count": len(violations),
            "rules": summary,
            "violations": violations[:safe_limit],
            "truncated": len(violations) > safe_limit,
        }
        if collected["not_expanded"]:
            response["not_expanded"] = collected["not_expanded"][:safe_limit]
        return response

    def fix_block_layers(
        self,
        name_pattern: str,
        target_layer: str,
        allowed_layers: list[str] | None = None,
        where: str = "direct",
        create_layer: bool = False,
        scope: str = "model",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        pattern = (name_pattern or "").strip()
        target = (target_layer or "").strip()
        if not pattern:
            raise ValidationError("name_pattern must name the blocks to move, for example '*LIGHT*'.")
        if not target:
            raise ValidationError("target_layer must name the layer the blocks belong on.")
        if where not in {"direct", "nested", "all"}:
            raise ValidationError("where must be 'direct', 'nested' or 'all'.")
        existing = {str(item["name"]).lower(): str(item["name"]) for item in self.adapter.list_layers(False)}
        target_exists = target.lower() in existing
        if not target_exists and not create_layer:
            raise ValidationError(
                f"Layer '{target}' does not exist. Pass create_layer=true to create it, or name an existing layer."
            )
        target = existing.get(target.lower(), target)
        if not dry_run:
            self.cad._require_write_enabled()
            rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="fix_block_layers")
            if rejection:
                return rejection
            self.cad._ensure_write()

        collected = collect_placements(self.adapter, scope, [pattern])
        if not collected["complete"]:
            if dry_run:
                return self._incomplete({"dry_run": True})
            return {
                "success": False,
                "code": "INCOMPLETE",
                "complete": False,
                "dry_run": False,
                "error": "Nothing was changed. " + _NOT_READ_YET,
            }
        placements = {placement.key: placement for placement in collected["placements"]}
        rule = {"type": "layer", "name_pattern": pattern, "layers": [target, *_clean(allowed_layers)]}
        violations = check_rules(list(placements.values()), [rule], {})

        direct: list[Placement] = []
        nested: dict[tuple[str, str], list[Placement]] = {}
        through_container: list[Placement] = []
        in_xref: list[Placement] = []
        outside = 0
        for violation in violations:
            placement = placements[violation["path"]]
            if placement.in_xref:
                in_xref.append(placement)
            elif placement.depth == 0:
                if where in {"direct", "all"}:
                    direct.append(placement)
                else:
                    outside += 1
            elif violation["fix"] == FIX_CONTAINER:
                through_container.append(placement)
            elif where in {"nested", "all"}:
                nested.setdefault((placement.containers[-1], placement.handles[-1]), []).append(placement)
            else:
                outside += 1

        safe_limit = self.settings.max_query_results
        symbols_fixed = len(direct) + sum(len(copies) for copies in nested.values())
        response: dict[str, Any] = {
            "success": True,
            "dry_run": dry_run,
            "complete": True,
            "name_pattern": pattern,
            "target_layer": target,
            "target_layer_exists": target_exists,
            "where": where,
            "violations_found": len(violations),
            "symbols_fixed": symbols_fixed,
            "violations_left": len(violations) - symbols_fixed,
        }
        warnings: list[str] = []
        if where in {"direct", "all"}:
            response["direct"] = {
                "references_to_change": len(direct),
                "by_block": _count_by_name(direct),
                "from_layers": dict(Counter(placement.layer for placement in direct).most_common()),
                "sample_handles": [placement.handles[-1] for placement in direct[:20]],
            }
        if where in {"nested", "all"}:
            changes = [
                {
                    "container": container,
                    "block_name": copies[0].block_name,
                    "handle": handle,
                    "from_layer": copies[0].layer,
                    "symbols_affected": len(copies),
                }
                for (container, handle), copies in nested.items()
            ]
            changes.sort(key=lambda change: (-change["symbols_affected"], change["container"].lower(), change["handle"]))
            response["nested"] = {
                "references_to_change": len(changes),
                "symbols_affected": sum(change["symbols_affected"] for change in changes),
                "changes": changes[:safe_limit],
            }
            if changes:
                warnings.append("Changing a reference inside a block changes every placed copy of that block.")
        not_fixed: dict[str, Any] = {}
        if through_container:
            not_fixed["through_container"] = {
                "count": len(through_container),
                "fix": FIX_CONTAINER,
                "reason": (
                    "These symbols are on layer 0 inside a block, so they show the layer of the block "
                    "that holds them. Move that block to the right layer instead."
                ),
                "samples": self._samples(through_container, 20),
            }
        if in_xref:
            not_fixed["in_xref"] = {
                "count": len(in_xref),
                "reason": "Inside an external reference; change them in the referenced drawing.",
                "samples": self._samples(in_xref, 20),
            }
        if outside:
            not_fixed["outside_where"] = {
                "count": outside,
                "reason": f"Not covered by where='{where}'; use where='all' to include them.",
            }
        if not_fixed:
            response["not_fixed"] = not_fixed
        if not target_exists:
            warnings.append(f"Layer '{target}' does not exist yet and will be created.")
        if warnings:
            response["warnings"] = warnings
        if dry_run:
            return response

        requested = [
            {"handle": placement.handles[-1], "block_name": placement.block_name, "container": None}
            for placement in direct
        ] + [
            {"handle": handle, "block_name": copies[0].block_name, "container": container}
            for (container, handle), copies in nested.items()
        ]
        results = self.adapter.set_reference_layers(requested, target, create_layer) if requested else []
        failed = [item for item in results if not item.get("success")]
        response["success"] = not failed
        response["result"] = {"references_changed": len(results) - len(failed), "failed": failed[:safe_limit]}
        return response

    # ----------------------------------------------------------- find_text, replace_text

    @staticmethod
    def _check_text_place(match: str, where: str, inside_blocks: list[str]) -> None:
        if match not in {"whole", "contains"}:
            raise ValidationError("match must be 'whole' (the entire label) or 'contains'.")
        if where not in _TEXT_PLACES:
            raise ValidationError("where must be 'direct', 'nested' or 'all'.")
        if inside_blocks and where == "direct":
            raise ValidationError("inside_blocks needs where='nested' or where='all'.")

    @staticmethod
    def _shown(item: dict) -> str:
        return " ".join(visible_text(item["raw"], item["kind"]).split())

    @staticmethod
    def _tally(table: dict[str, dict[str, int]], key: str, labels: int) -> None:
        entry = table.setdefault(key, {"objects": 0, "labels": 0})
        entry["objects"] += 1
        entry["labels"] += labels

    def find_text(
        self,
        text: str,
        match: str = "whole",
        case_sensitive: bool = True,
        where: str = "all",
        layer: str | None = None,
        inside_blocks: list[str] | None = None,
        scope: str = "model",
        limit: int = 100,
    ) -> dict:
        blocks = _clean(inside_blocks)
        self._check_text_place(match, where, blocks)
        if not text or not text.strip():
            raise ValidationError("text must not be empty.")
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        found = self.adapter.list_text_objects(where, layer or None, blocks or None, scope)
        if not found["complete"]:
            return self._incomplete()
        by_layer: dict[str, dict[str, int]] = {}
        by_container: dict[str, dict[str, int]] = {}
        by_kind: dict[str, dict[str, int]] = {}
        samples: list[dict] = []
        objects = labels = 0
        for item in found["objects"]:
            if not text_matches(item["raw"], item["kind"], text, match, case_sensitive):
                continue
            shown = int(found["instances"].get(item["container"], 0)) if item["container"] else 1
            objects += 1
            labels += shown
            self._tally(by_layer, item["layer"], shown)
            self._tally(by_container, item["container"] or _IN_DRAWING, shown)
            self._tally(by_kind, item["kind"], shown)
            if len(samples) < safe_limit:
                sample = {
                    "handle": item["handle"],
                    "kind": item["kind"],
                    "layer": item["layer"],
                    "container": item["container"],
                    "tag": item["tag"],
                    "text": self._shown(item),
                    "labels": shown,
                }
                if item.get("in_xref"):
                    sample["in_xref"] = True
                samples.append(sample)
        return {
            "success": True,
            "complete": True,
            "text": text,
            "match": match,
            "objects": objects,
            "labels": labels,
            "by_layer": by_layer,
            "by_container": by_container,
            "by_kind": by_kind,
            "samples": samples,
            "truncated": objects > len(samples),
        }

    @staticmethod
    def _replacement_pairs(replacements: list[dict], match: str, case_sensitive: bool) -> list[tuple[str, str]]:
        if not replacements:
            raise ValidationError("replacements must hold at least one {'find': ..., 'replace': ...} pair.")
        pairs: list[tuple[str, str]] = []
        seen: set[str] = set()
        for number, item in enumerate(replacements, start=1):
            if not isinstance(item, dict) or not isinstance(item.get("find"), str) or not isinstance(item.get("replace"), str):
                raise ValidationError(f"replacement {number} must be an object with the texts 'find' and 'replace'.")
            find = item["find"].strip() if match == "whole" else item["find"]
            if not find.strip():
                raise ValidationError(f"replacement {number}: find must not be empty.")
            if find == item["replace"]:
                raise ValidationError(f"replacement {number}: find and replace are the same text.")
            key = find if case_sensitive else find.casefold()
            if key in seen:
                raise ValidationError(f"replacement {number}: '{find}' is searched for twice.")
            seen.add(key)
            pairs.append((find, item["replace"]))
        return pairs

    def replace_text(
        self,
        replacements: list[dict],
        match: str = "whole",
        case_sensitive: bool = True,
        where: str = "all",
        layer: str | None = None,
        inside_blocks: list[str] | None = None,
        scope: str = "model",
        limit: int = 100,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        blocks = _clean(inside_blocks)
        self._check_text_place(match, where, blocks)
        pairs = self._replacement_pairs(replacements, match, case_sensitive)
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        if not dry_run:
            self.cad._require_write_enabled()
            rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="replace_text")
            if rejection:
                return rejection
            self.cad._ensure_write()

        found = self.adapter.list_text_objects(where, layer or None, blocks or None, scope)
        if not found["complete"]:
            if dry_run:
                return self._incomplete({"dry_run": True})
            return {
                "success": False,
                "code": "INCOMPLETE",
                "complete": False,
                "dry_run": False,
                "error": "Nothing was changed. " + _NOT_READ_YET,
            }

        changes: list[dict] = []
        skipped: list[dict] = []
        per_pair = [{"find": find, "replace": replacement, "objects": 0, "labels": 0} for find, replacement in pairs]
        by_layer: dict[str, dict[str, int]] = {}
        by_container: dict[str, dict[str, int]] = {}
        for item in found["objects"]:
            new_raw, status = plan_replacement(item["raw"], item["kind"], pairs, match, case_sensitive)
            if status == "no_match":
                continue
            reason = None
            if status == "skipped_formatting":
                reason = "formatting inside the match"
            elif item.get("in_xref"):
                reason = "inside an external reference"
            elif not visible_text(new_raw or "", item["kind"]).strip():
                reason = "the label would be empty"
            if reason is not None:
                skipped.append(
                    {
                        "handle": item["handle"],
                        "kind": item["kind"],
                        "layer": item["layer"],
                        "container": item["container"],
                        "text": self._shown(item),
                        "reason": reason,
                    }
                )
                continue
            shown = int(found["instances"].get(item["container"], 0)) if item["container"] else 1
            for entry, (find, _replacement) in zip(per_pair, pairs):
                if text_matches(item["raw"], item["kind"], find, match, case_sensitive):
                    entry["objects"] += 1
                    entry["labels"] += shown
            self._tally(by_layer, item["layer"], shown)
            self._tally(by_container, item["container"] or _IN_DRAWING, shown)
            changes.append({"item": item, "new": new_raw, "labels": shown})

        response: dict[str, Any] = {
            "success": True,
            "dry_run": dry_run,
            "complete": True,
            "match": match,
            "objects_to_change": len(changes),
            "labels_affected": sum(change["labels"] for change in changes),
            "by_replacement": per_pair,
            "by_layer": by_layer,
            "by_container": by_container,
            "samples": [
                {
                    "handle": change["item"]["handle"],
                    "kind": change["item"]["kind"],
                    "layer": change["item"]["layer"],
                    "container": change["item"]["container"],
                    "tag": change["item"]["tag"],
                    "old": self._shown(change["item"]),
                    "new": " ".join(visible_text(change["new"], change["item"]["kind"]).split()),
                    "labels": change["labels"],
                }
                for change in changes[:safe_limit]
            ],
            "skipped_count": len(skipped),
            "skipped": skipped[:safe_limit],
        }
        warnings = []
        if any(change["item"]["container"] for change in changes):
            warnings.append("Changing text inside a block changes every placed copy of that block.")
        if skipped:
            warnings.append("Some matching labels are not changed; see skipped for each one and the reason.")
        if warnings:
            response["warnings"] = warnings
        if dry_run:
            return response

        requested = [
            {"handle": change["item"]["handle"], "old": change["item"]["raw"], "new": change["new"]}
            for change in changes
        ]
        results = self.adapter.set_text_values(requested) if requested else []
        labels_of = {change["item"]["handle"]: change["labels"] for change in changes}
        failed = [item for item in results if not item.get("success")]
        response["success"] = not failed
        response["result"] = {
            "objects_changed": len(results) - len(failed),
            "labels_changed": sum(labels_of[item["handle"]] for item in results if item.get("success")),
            "failed": failed[:safe_limit],
        }
        return response

    # ---------------------------------------------------------------- draw_block_legend

    @staticmethod
    def _legend_point(insertion_point: list[float] | None) -> list[float] | None:
        if insertion_point is None:
            return None
        values = list(insertion_point) if isinstance(insertion_point, (list, tuple)) else []
        if len(values) not in {2, 3} or not all(
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in values
        ):
            raise ValidationError("insertion_point must be [x, y] or [x, y, z] in drawing units.")
        return [float(value) for value in values] + [0.0] * (3 - len(values))

    def _right_of_drawing(self, gap: float) -> list[float]:
        """A point to the right of everything drawn, level with its top."""
        try:
            extents = self.adapter.get_drawing_extents()
            low = [float(value) for value in extents["min"][:2]]
            high = [float(value) for value in extents["max"][:2]]
        except Exception:  # noqa: BLE001 - only a proposed point; any failure falls back to the origin
            return [0.0, 0.0, 0.0]
        if not all(math.isfinite(value) for value in low + high) or low[0] > high[0] or low[1] > high[1]:
            return [0.0, 0.0, 0.0]
        return [high[0] + gap, high[1], 0.0]

    def draw_block_legend(
        self,
        name_patterns: list[str],
        insertion_point: list[float] | None = None,
        title: str = "Legend",
        descriptions: dict[str, str] | None = None,
        layer: str = "MCP-LEGEND",
        text_height: float = 250.0,
        include_symbols: bool = False,
        exclude_layers: list[str] | None = None,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        patterns = _clean(name_patterns)
        if not patterns:
            raise ValidationError("name_patterns must list the blocks to show, for example ['*LIGHT*'].")
        if isinstance(text_height, bool) or not isinstance(text_height, (int, float)) or not math.isfinite(text_height) or text_height <= 0:
            raise ValidationError("text_height must be a number above zero, in drawing units.")
        height = float(text_height)
        point = self._legend_point(insertion_point)
        legend_layer = (layer or "").strip()
        if not legend_layer or any(character in _LAYER_NAME_FORBIDDEN for character in legend_layer):
            raise ValidationError("layer must be one plain layer name for the legend, without wildcards.")
        heading = (title or "").strip()
        if not heading:
            raise ValidationError("title must not be empty.")
        if descriptions is not None and (
            not isinstance(descriptions, dict)
            or not all(isinstance(key, str) and isinstance(value, str) for key, value in descriptions.items())
        ):
            raise ValidationError("descriptions must map block names to texts, for example {'392 - LIGHT': 'Downlight 12 W'}.")
        described = {key.strip().lower(): value.strip() for key, value in (descriptions or {}).items()}
        if not dry_run and point is None:
            raise ValidationError(
                "insertion_point is needed to draw the table. Run the preview first: it proposes a point "
                "to the right of the drawing."
            )
        existing = {str(item["name"]).lower(): str(item["name"]) for item in self.adapter.list_layers(False)}
        layer_exists = legend_layer.lower() in existing
        legend_layer = existing.get(legend_layer.lower(), legend_layer)
        if not dry_run:
            self.cad._require_write_enabled()
            rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="draw_block_legend")
            if rejection:
                return rejection
            self.cad._ensure_write()

        collected = collect_placements(self.adapter, "model", patterns, None, [legend_layer, *_clean(exclude_layers)])
        if not collected["complete"]:
            if dry_run:
                return self._incomplete({"dry_run": True})
            return {
                "success": False,
                "code": "INCOMPLETE",
                "complete": False,
                "dry_run": False,
                "error": "Nothing was drawn. " + _NOT_READ_YET,
            }
        counts = _count_by_name(collected["placements"])
        quantities = {name: counts[name] for name in sorted(counts, key=lambda name: (name.lower(), name))}
        total = sum(quantities.values())
        if not quantities and not dry_run:
            raise ValidationError(f"No block matching {', '.join(patterns)} is placed in the drawing; nothing was drawn.")

        with_descriptions = any(described.get(name.lower()) for name in quantities)
        lead = [""] if include_symbols else []
        header = (["Symbol"] if include_symbols else []) + ["Block"] + (["Description"] if with_descriptions else []) + ["Quantity"]
        middle = [""] if with_descriptions else []
        body = [
            lead + [name] + ([described.get(name.lower(), "")] if with_descriptions else []) + [str(quantity)]
            for name, quantity in quantities.items()
        ]
        rows = [[heading], header, *body, lead + ["Total"] + middle + [str(total)]]
        symbols = [None, None, *quantities, None] if include_symbols else None

        def widest(text: str) -> int:
            return max((len(line) for line in text.splitlines()), default=0)

        units = [max(widest(row[column]) for row in rows[1:]) * _LEGEND_CHARACTER + _LEGEND_PADDING for column in range(len(header))]
        short = widest(heading) * _LEGEND_CHARACTER + _LEGEND_PADDING - sum(units)
        if short > 0:
            units[header.index("Block")] += short
        column_widths = [unit * height for unit in units]
        row_height = _LEGEND_ROW * height

        response: dict[str, Any] = {
            "success": True,
            "dry_run": dry_run,
            "complete": True,
            "title": heading,
            "layer": legend_layer,
            "layer_exists": layer_exists,
            "text_height": height,
            "insertion_point": point,
            "rows": rows,
            "quantities": quantities,
            "total": total,
            "excluded_references": collected["excluded"],
            "column_widths": column_widths,
            "row_height": row_height,
            "table_size": {"width": sum(column_widths), "height": row_height * len(rows)},
        }
        notes: list[str] = []
        warnings: list[str] = []
        if point is None:
            response["proposed_insertion_point"] = self._right_of_drawing(_LEGEND_GAP * height)
            notes.append(
                "No insertion_point was given. The proposed point is the table's top left corner, to the right of "
                "everything drawn; pass it as insertion_point (or another point) to draw the table."
            )
        if not quantities:
            notes.append(f"No block matching {', '.join(patterns)} is placed in the drawing; nothing would be drawn.")
        if notes:
            response["note"] = " ".join(notes)
        if collected["excluded"]:
            warnings.append(
                f"{collected['excluded']} matching symbols on the legend layer or the excluded layers were left out of the quantities."
            )
        warnings.extend(_not_expanded_notes(collected["not_expanded"]))
        if include_symbols:
            warnings.append(
                f"The sample symbols are ordinary block references on layer '{legend_layer}'. Other counts include them "
                f"unless you pass exclude_layers=['{legend_layer}']; this tool always leaves its own layer out."
            )
        if not layer_exists:
            warnings.append(f"Layer '{legend_layer}' does not exist yet and will be created.")
        if warnings:
            response["warnings"] = warnings
        if dry_run:
            return response

        drawn = self.adapter.draw_table(point, rows, legend_layer, height, column_widths, row_height, symbols)
        result: dict[str, Any] = {"table_handle": drawn["handle"], "symbol_handles": list(drawn.get("symbol_handles", []))}
        if drawn.get("symbols_failed"):
            result["symbols_failed"] = drawn["symbols_failed"]
            names = ", ".join(item["block_name"] for item in drawn["symbols_failed"])
            response.setdefault("warnings", []).append(f"The table was drawn, but no sample symbol could be placed for: {names}.")
        if "width" in drawn and "height" in drawn:
            response["table_size"] = {"width": drawn["width"], "height": drawn["height"]}
        response["result"] = result
        return response

    # ----------------------------------------------------------- compare_block_placements

    @staticmethod
    def _same_path(left: str, right: str) -> bool:
        return left.replace("\\", "/").rstrip("/").lower() == right.replace("\\", "/").rstrip("/").lower()

    def _open_document(self, wanted: str, label: str, documents: list[dict]) -> dict:
        """The open drawing meant by ``wanted``: its full path, or its name when only one has it."""
        text = (wanted or "").strip()
        open_names = ", ".join(sorted(str(item.get("name", "")) for item in documents)) or "none"
        if not text:
            raise ValidationError(f"{label} must name a drawing that is open in ZWCAD. Open drawings: {open_names}.")
        found = [item for item in documents if item.get("full_name") and self._same_path(str(item["full_name"]), text)]
        if not found:
            found = [item for item in documents if str(item.get("name", "")).lower() == text.lower()]
        if not found:
            raise ValidationError(
                f"{label}: '{text}' is not open in ZWCAD. Open both revisions first. Open drawings: {open_names}."
            )
        if len(found) > 1:
            paths = ", ".join(str(item.get("full_name") or item.get("name")) for item in found)
            raise ValidationError(f"{label}: more than one open drawing is called '{text}'. Give the full path instead: {paths}.")
        return found[0]

    @staticmethod
    def _difference_text(record: dict) -> str:
        return "; ".join(f"{item['what']}: {item['before']} -> {item['after']}" for item in record.get("differences", ()))

    def _change_tables(self, result: dict) -> dict[str, list[list[Any]]]:
        """The comparison as one table per kind of change."""

        def inside(record: dict) -> str:
            return " > ".join(record["containers"])

        def place(record: dict) -> list[Any]:
            return [record["block_name"], *record["position"], record["layer"], inside(record), record["path"]]

        return {
            "Added": [["Block", "X", "Y", "Z", "Layer", "Inside", "Path"], *(place(record) for record in result["added"])],
            "Removed": [["Block", "X", "Y", "Z", "Layer", "Inside", "Path"], *(place(record) for record in result["removed"])],
            "Moved": [
                ["Block", "From X", "From Y", "To X", "To Y", "Distance", "Inside", "Path", "Other changes"],
                *(
                    [
                        record["block_name"],
                        record["from"][0],
                        record["from"][1],
                        record["to"][0],
                        record["to"][1],
                        record["distance"],
                        inside(record),
                        record["path"],
                        self._difference_text(record),
                    ]
                    for record in result["moved"]
                ),
            ],
            "Changed": [
                ["Block", "X", "Y", "Z", "Layer", "Inside", "Path", "Changes"],
                *([*place(record), self._difference_text(record)] for record in result["changed"]),
            ],
            "Containers moved": [
                ["Container", "Handle", "Symbols", "Move X", "Move Y", "Distance"],
                *(
                    [record["container"], record["handle"], record["symbols"], *record["vector"], record["distance"]]
                    for record in result["containers_moved"]
                ),
            ],
        }

    @staticmethod
    def _change_list(result: dict) -> list[list[Any]]:
        """The comparison as one table, for a .csv file."""
        rows: list[list[Any]] = [
            ["Change", "Block", "X", "Y", "From X", "From Y", "Distance", "Layer", "Inside", "Path", "Details"]
        ]
        for kind in ("added", "removed"):
            for record in result[kind]:
                rows.append(
                    [kind, record["block_name"], record["position"][0], record["position"][1], "", "", "", record["layer"],
                     " > ".join(record["containers"]), record["path"], ""]
                )
        for record in result["moved"]:
            rows.append(
                ["moved", record["block_name"], record["to"][0], record["to"][1], record["from"][0], record["from"][1],
                 record["distance"], "", " > ".join(record["containers"]), record["path"], LightingService._difference_text(record)]
            )
        for record in result["changed"]:
            rows.append(
                ["changed", record["block_name"], record["position"][0], record["position"][1], "", "", "", record["layer"],
                 " > ".join(record["containers"]), record["path"], LightingService._difference_text(record)]
            )
        for record in result["containers_moved"]:
            rows.append(
                ["container moved", record["container"], "", "", "", "", record["distance"], "", "", record["handle"],
                 f"{record['symbols']} symbols moved by ({record['vector'][0]:g}, {record['vector'][1]:g})"]
            )
        return rows

    def compare_block_placements(
        self,
        before: str,
        after: str,
        name_patterns: list[str],
        tolerance: float = 1.0,
        offset: list[float] | None = None,
        use_handles: bool = True,
        limit: int = 200,
        file_path: str | None = None,
        delimiter: str = ";",
        overwrite: bool = False,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        patterns = _clean(name_patterns)
        if not patterns:
            raise ValidationError("name_patterns must name at least one block, for example ['*LIGHT*'].")
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance < 0:
            raise ValidationError("tolerance must be zero or a positive number, in drawing units.")
        shift = list(offset) if isinstance(offset, (list, tuple)) else ([] if offset is not None else [0.0, 0.0])
        if len(shift) not in {2, 3} or not all(
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in shift
        ):
            raise ValidationError("offset must be [dx, dy]: how far the newer drawing was moved against the older one.")
        shift = [float(shift[0]), float(shift[1])]
        safe_limit = min(max(1, limit), self.settings.max_query_results)

        documents = self.adapter.list_documents()
        older = self._open_document(before, "before", documents)
        newer = self._open_document(after, "after", documents)
        if older is newer:
            raise ValidationError("before and after are the same drawing; open the two revisions and name both.")

        def shown(document: dict) -> str:
            name = str(document.get("name", ""))
            unique = sum(1 for item in documents if str(item.get("name", "")).lower() == name.lower()) == 1
            return name if unique else str(document.get("full_name") or name)

        target = None
        kind = ""
        writing = bool(file_path) and not dry_run
        if file_path:
            target = self.cad.paths.check(file_path, "file_path")
            kind = target.suffix.lower().lstrip(".")
            if kind not in {"xlsx", "csv"}:
                raise ValidationError("file_path must end in .xlsx or .csv.")
            if delimiter not in {";", ","}:
                raise ValidationError("delimiter must be ';' or ','.")
            if not target.parent.is_dir():
                raise ValidationError(f"The folder does not exist: {target.parent}")
            if target.is_dir():
                raise ValidationError(f"file_path is a folder, not a file: {target}")
            if writing:
                rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="compare_block_placements")
                if rejection:
                    return rejection

        def not_read(progress: str) -> dict:
            if writing:
                return {
                    "success": False,
                    "code": "INCOMPLETE",
                    "complete": False,
                    "dry_run": False,
                    "error": "Nothing was written. " + _NOT_READ_YET,
                    "progress": progress,
                }
            return self._incomplete({"progress": progress})

        started = time.monotonic()
        first = collect_placements(self.adapter, "model", patterns, document=str(older.get("full_name") or older["name"]))
        if not first["complete"]:
            return not_read(f"Reading {shown(older)}.")
        if time.monotonic() - started > _COMPARE_FIRST_SECONDS:
            return not_read(f"{shown(older)} has been read; {shown(newer)} is next.")
        second = collect_placements(self.adapter, "model", patterns, document=str(newer.get("full_name") or newer["name"]))
        if not second["complete"]:
            return not_read(f"{shown(older)} has been read; reading {shown(newer)}.")

        result = compare_placements(
            first["placements"],
            second["placements"],
            float(tolerance),
            (shift[0], shift[1]),
            use_handles,
            first["top_positions"],
            second["top_positions"],
        )
        totals = result["totals"]
        response: dict[str, Any] = {
            "success": True,
            "complete": True,
            "before": {"document": shown(older), "symbols": len(first["placements"])},
            "after": {"document": shown(newer), "symbols": len(second["placements"])},
            "name_patterns": patterns,
            "tolerance": float(tolerance),
            "offset": shift,
            "use_handles": use_handles,
            "handles_used": result["handles_used"],
            "identical": not any(totals[key] for key in ("added", "removed", "moved", "changed")),
            "summary": [{"block_name": name, **row} for name, row in result["summary"].items()],
            "totals": totals,
        }
        for key in _CHANGE_LISTS:
            response[key] = result[key][:safe_limit]
        truncated = {key: len(result[key]) for key in _CHANGE_LISTS if len(result[key]) > safe_limit}
        if truncated:
            response["truncated"] = truncated
        notes = ["Positions are in each drawing's own coordinates. Symbols inside other blocks are included."]
        unsure = use_handles and not result["handles_used"] and first["placements"] and second["placements"]
        if unsure and not response["identical"]:
            evidence = result["handle_evidence"]
            if not result["shared_handles"]:
                reason = "The two drawings share no object handles"
            elif evidence["same_spot"]:
                reason = (
                    f"Of {evidence['same_spot']} symbols found at the same spot in both drawings only "
                    f"{evidence['same_spot_same_object']} are the same object by handle"
                )
            else:
                reason = "The handles the two drawings share belong to different blocks"
            notes.append(
                f"{reason}, so moved symbols were not looked for: a moved symbol shows as one removed and one "
                "added. That is normal when the newer file was exported again instead of edited."
            )
        notes.extend(_not_expanded_notes([*first["not_expanded"], *second["not_expanded"]]))
        response["notes"] = notes
        response["active_document"] = self.adapter.get_current_document().get("name")

        if target is None:
            return response
        response.update(dry_run=dry_run, file_path=str(target), format=kind)
        if dry_run:
            response["file_exists"] = target.exists()
            if response["file_exists"] and not overwrite:
                response["note"] = "The file already exists. It is only replaced when overwrite=true."
            return response
        if target.exists() and not overwrite:
            raise ValidationError(f"The file already exists: {target}. Pass overwrite=true to replace it.")
        heading = ["Block", *(key.capitalize() for key in COUNT_KEYS)]
        counts = [[row["block_name"], *(row[key] for key in COUNT_KEYS)] for row in response["summary"]]
        file_notes = [
            f"Compared: {shown(older)} (before) with {shown(newer)} (after)",
            f"Date: {datetime.now():%Y-%m-%d}",
            f"Blocks compared: {', '.join(patterns)}",
            f"Same spot means within {float(tolerance):g} drawing units; offset taken off the newer drawing: ({shift[0]:g}, {shift[1]:g})",
            *notes,
        ]
        summary_table = [heading, *counts, ["Total", *(totals[key] for key in COUNT_KEYS)], [], *([note] for note in file_notes)]
        try:
            if kind == "xlsx":
                write_xlsx(target, {"Summary": summary_table, **self._change_tables(result)})
            else:
                per_block = [
                    [f"{row[0]}: " + ", ".join(f"{key} {value}" for key, value in zip(COUNT_KEYS, row[1:]))] for row in counts
                ]
                write_csv(target, [*self._change_list(result), [], *([note] for note in file_notes), *per_block], delimiter)
        except OSError as exc:
            raise ValidationError(
                f"Cannot write {target.name}: {exc}. If the file is open in another program, close it and try again."
            ) from exc
        response["size_bytes"] = target.stat().st_size
        return response
