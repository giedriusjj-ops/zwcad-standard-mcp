from __future__ import annotations

import copy
import itertools
import re
from pathlib import Path
from typing import Any

from zwcad_standard_mcp.areas import Outline
from zwcad_standard_mcp.errors import EntityNotFoundError, ValidationError
from zwcad_standard_mcp.geometry import outline_area, outline_length
from zwcad_standard_mcp.models import (
    EntityCreateSpec,
    EntityQuerySpec,
    LayerSpec,
    PlotScopeRequest,
)
from zwcad_standard_mcp.placements import expand_placements, Definition, Reference, pattern_matcher, relevant_blocks


from .base import CadAdapter


class FakeCadAdapter(CadAdapter):
    """Deterministic in-memory adapter for tests and MCP schema inspection."""

    def __init__(self) -> None:
        self._handles = itertools.count(100)
        self.document = {
            "name": "sample.dwg",
            "full_name": "C:/drawings/sample.dwg",
            "path": "C:/drawings",
            "saved": True,
            "readonly": False,
            "active_layout": "Model",
        }
        self._documents = [self.document]
        # Other open drawings, each held by its own fake adapter: name or full path -> adapter.
        self.revisions: dict[str, "FakeCadAdapter"] = {}
        self.layers = {
            "0": {"name": "0", "color": 7, "linetype": "Continuous", "on": True, "locked": False, "frozen": False},
            "OUTLINE": {"name": "OUTLINE", "color": 7, "linetype": "Continuous", "on": True, "locked": False, "frozen": False},
            "DIM": {"name": "DIM", "color": 2, "linetype": "Continuous", "on": True, "locked": False, "frozen": False},
        }
        self.layouts = [
            {"name": "Model", "tab_order": 0, "model_space": True, "active": True},
            {"name": "Layout1", "tab_order": 1, "model_space": False, "active": False},
        ]
        self.entities: dict[str, dict[str, Any]] = {
            "10": {"handle": "10", "object_name": "AcDbLine", "entity_type": "line", "layer": "0", "StartPoint": [0, 0, 0], "EndPoint": [100, 0, 0], "layout": "Model"},
            "11": {"handle": "11", "object_name": "AcDbCircle", "entity_type": "circle", "layer": "OUTLINE", "Center": [50, 50, 0], "Radius": 10, "layout": "Model"},
            "12": {
                "handle": "12",
                "object_name": "AcDbBlockReference",
                "entity_type": "block_reference",
                "layer": "0",
                "layout": "Layout1",
                "block_name": "A3_TITLE_BLOCK",
                "has_attributes": True,
                "insertion_point": [0, 0, 0],
                "attributes": [
                    {"tag": "DESIGNER", "text": "Alice", "handle": "A1", "constant": False},
                    {"tag": "DATE", "text": "", "handle": "A2", "constant": False},
                ],
            },
        }
        self.selected_handles = ["10", "11"]
        self.block_definitions = [
            {"name": "A3_TITLE_BLOCK", "entity_count": 12, "is_layout": False, "is_xref": False},
        ]
        # block name -> {nested block name: occurrences inside one instance}
        self.nested_blocks: dict[str, dict[str, int]] = {}
        # block name -> the block references drawn inside it, with positions. Optional:
        # a container listed only in nested_blocks gets its children at the origin.
        self.block_contents: dict[str, list[dict[str, Any]]] = {}
        # Polylines that may be room or zone outlines: handle, layer, closed, vertices, bulges.
        self.outlines: list[dict[str, Any]] = []
        # Texts: handle, layer, kind (text or mtext), text, position.
        self.labels: list[dict[str, Any]] = []
        # Texts inside block definitions: block name -> the same records as labels.
        self.block_texts: dict[str, list[dict[str, Any]]] = {}
        # Lines, polylines, arcs and splines: handle, layer, type, length; per block for nested ones.
        self.linear: list[dict[str, Any]] = []
        self.block_linear: dict[str, list[dict[str, Any]]] = {}
        self.units = 4
        # Tables drawn by draw_table, and blocks that cannot be placed as a sample.
        self.tables: list[dict[str, Any]] = []
        self.uninsertable: set[str] = set()
        self.undo_depth = 0
        # How often the tool wrapper asked to forget what was read.
        self.readings_released = 0

    def _entity(self, handle: str) -> dict[str, Any]:
        try:
            return self.entities[handle]
        except KeyError as exc:
            raise EntityNotFoundError(f"Entity handle not found: {handle}") from exc

    def diagnose(self) -> dict:
        return {
            "success": True,
            "connected": True,
            "checks": [
                {"name": "com_connection", "ok": True, "prog_id": "FAKE"},
                {"name": "active_document", "ok": True, "document": self.get_current_document()},
            ],
        }

    def get_app_info(self) -> dict:
        return {"prog_id": "FAKE", "version": "2026", "path": "C:/Program Files/ZWCAD/zwcad.exe", "visible": True, "caption": "ZWCAD"}

    def get_current_document(self) -> dict:
        return copy.deepcopy(self.document)

    def list_documents(self) -> list[dict]:
        return [copy.deepcopy(doc) for doc in self._documents]

    def scan_cad_folder(self, path: str, recursive: bool = False) -> dict:
        root = Path(path)
        files = [
            {"name": "A001.dwg", "path": str(root / "A001.dwg")},
            {"name": "A002.dwg", "path": str(root / "A002.dwg")},
        ]
        return {
            "folder": str(root),
            "recursive": recursive,
            "count": len(files),
            "files": files,
        }

    def open_document(self, path: str, read_only: bool = False) -> dict:
        target = Path(path)
        new_doc = {
            "name": target.name,
            "full_name": str(target),
            "path": str(target.parent),
            "saved": True,
            "readonly": read_only,
            "active_layout": "Model",
        }
        self._documents.append(new_doc)
        return copy.deepcopy(new_doc)

    def close_document(self, name: str, save_changes: bool = False) -> dict:
        for index, doc in enumerate(self._documents):
            if doc["name"] == name:
                self._documents.pop(index)
                if self._documents:
                    self.document = self._documents[-1]
                return {"closed": True, "name": name, "save_changes": save_changes}
        raise ValidationError(f"Document not found: {name}")

    def activate_document(self, name: str) -> dict:
        for doc in self._documents:
            if doc["name"] == name:
                self.document = doc
                return self.get_current_document()
        raise ValidationError(f"Document not found: {name}")

    def save_document(self, file_path: str | None = None) -> dict:
        if file_path:
            self.document["full_name"] = file_path
            self.document["name"] = Path(file_path).name
        self.document["saved"] = True
        return {"saved": True, "file_path": self.document["full_name"]}

    def list_layers(self, detail: bool = True) -> list[dict]:
        results = []
        for item in self.layers.values():
            data = copy.deepcopy(item)
            if not detail:
                data = {"name": data["name"], "color": data["color"]}
            results.append(data)
        return results

    def ensure_layers(self, layers: list[LayerSpec]) -> list[dict]:
        results = []
        for spec in layers:
            existing = next((name for name in self.layers if name.lower() == spec.name.lower()), None)
            created = existing is None
            key = spec.name if created else existing
            if created:
                self.layers[key] = {"name": spec.name, "color": 7, "linetype": "Continuous", "on": True, "locked": False, "frozen": False}
            updated = []
            for field in ("color", "linetype", "on", "locked", "frozen"):
                value = getattr(spec, field)
                if value is not None:
                    self.layers[key][field] = value
                    updated.append(field)
            results.append({"name": spec.name, "success": True, "created": created, "updated_properties": updated})
        return results

    def audit_drawing(self, sample_limit: int) -> dict:
        type_counts: dict[str, int] = {}
        layer_counts: dict[str, int] = {}
        block_counts: dict[str, int] = {}
        for entity in self.entities.values():
            type_counts[entity["entity_type"]] = type_counts.get(entity["entity_type"], 0) + 1
            layer_counts[entity["layer"]] = layer_counts.get(entity["layer"], 0) + 1
            if entity["entity_type"] == "block_reference":
                block_counts[entity["block_name"]] = block_counts.get(entity["block_name"], 0) + 1
        return {
            "document": self.get_current_document(),
            "entity_total": len(self.entities),
            "entity_types": type_counts,
            "entities_by_layer": layer_counts,
            "block_references": block_counts,
            "layer_count": len(self.layers),
            "layout_count": len(self.layouts),
            "sample_entities": list(copy.deepcopy(self.entities.values()))[:sample_limit],
        }

    def get_selected_entities(self, limit: int) -> list[dict]:
        results = []
        for handle in self.selected_handles[:limit]:
            entity = copy.deepcopy(self._entity(handle))
            entity["space"] = entity.get("layout", "Model")
            entity["bounding_box"] = self._fake_bounds(entity)
            results.append(entity)
        return results

    def _fake_bounds(self, entity: dict) -> dict:
        et = entity.get("entity_type", "")
        if et == "line":
            sp = entity.get("StartPoint", [0, 0, 0])
            ep = entity.get("EndPoint", [0, 0, 0])
            return {"min": [min(sp[0], ep[0]), min(sp[1], ep[1]), 0.0], "max": [max(sp[0], ep[0]), max(sp[1], ep[1]), 0.0]}
        if et == "circle":
            c = entity.get("Center", [0, 0, 0])
            r = entity.get("Radius", 0)
            return {"min": [c[0] - r, c[1] - r, 0.0], "max": [c[0] + r, c[1] + r, 0.0]}
        return {"min": [0.0, 0.0, 0.0], "max": [10.0, 10.0, 0.0]}

    def query_entities(self, query: EntityQuerySpec) -> list[dict]:
        results = []
        for entity in self.entities.values():
            if query.scope == "model" and entity.get("layout") != "Model":
                continue
            if query.scope == "paper" and entity.get("layout") == "Model":
                continue
            if query.entity_type and entity["entity_type"].lower() != query.entity_type.lower():
                continue
            if query.layer and entity["layer"].lower() != query.layer.lower():
                continue
            if query.block_name and entity.get("block_name", "").lower() != query.block_name.lower():
                continue
            if query.text_contains and query.text_contains.lower() not in entity.get("text", "").lower():
                continue
            results.append(copy.deepcopy(entity))
            if len(results) >= query.limit:
                break
        return results

    def get_entity_details(self, handles: list[str]) -> list[dict]:
        results = []
        for handle in handles:
            try:
                results.append({"success": True, **copy.deepcopy(self._entity(handle))})
            except Exception as exc:
                results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def update_entity_properties(self, handles: list[str], properties: dict[str, Any]) -> list[dict]:
        results = []
        for handle in handles:
            try:
                entity = self._entity(handle)
                before = copy.deepcopy(entity)
                for key, value in properties.items():
                    if value is not None:
                        entity[key] = value
                results.append({"success": True, "handle": handle, "before": before, "after": copy.deepcopy(entity), "changed": [k for k, v in properties.items() if v is not None]})
            except Exception as exc:
                results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def transform_entities(self, action: str, handles: list[str], params: dict[str, Any]) -> list[dict]:
        results = []
        for handle in handles:
            try:
                entity = self._entity(handle)
                item = {"success": True, "handle": handle, "action": action}
                if action in {"copy", "mirror"}:
                    new_handle = str(next(self._handles))
                    self.entities[new_handle] = copy.deepcopy(entity)
                    self.entities[new_handle]["handle"] = new_handle
                    item["new_handle"] = new_handle
                    if action == "mirror" and not params.get("keep_original", True):
                        del self.entities[handle]
                results.append(item)
            except Exception as exc:
                results.append({"success": False, "handle": handle, "action": action, "error": str(exc)})
        return results

    def delete_entities(self, handles: list[str]) -> list[dict]:
        results = []
        for handle in handles:
            try:
                deleted = self.entities.pop(handle)
                results.append({"success": True, "handle": handle, "deleted": deleted})
            except KeyError:
                results.append({"success": False, "handle": handle, "error": "not found"})
        return results

    def create_entities(self, entities: list[EntityCreateSpec]) -> list[dict]:
        results = []
        for index, spec in enumerate(entities):
            handle = str(next(self._handles))
            self.entities[handle] = {
                "handle": handle,
                "object_name": f"Fake{spec.entity_type}",
                "entity_type": spec.entity_type,
                "layer": spec.layer,
                "layout": "Model",
                **copy.deepcopy(spec.params),
            }
            results.append({"success": True, "index": index, "entity_type": spec.entity_type, "handle": handle, "layer": spec.layer})
        return results

    def list_layouts(self) -> list[dict]:
        return copy.deepcopy(self.layouts)

    def get_layout_plot_settings(self, layout_name: str | None) -> dict:
        name = layout_name or self.document.get("active_layout", "Model")
        for layout in self.layouts:
            if layout["name"] == name:
                return {
                    "name": layout["name"],
                    "config_name": "DWG To PDF.pc3",
                    "canonical_media_name": "A3",
                    "plot_device": "DWG To PDF.pc3",
                    "plot_type": "layout" if not layout.get("model_space") else "display",
                    "paper_units": "millimeters",
                    "plot_scale": [1, 1],
                    "std_scale_name": "1:1",
                    "std_scale": 1.0,
                    "plot_rotation": "0_degrees",
                    "plot_origin": [0, 0],
                    "center_plot": True,
                    "plot_hidden": False,
                    "plot_with_lineweights": True,
                    "plot_with_plot_styles": False,
                    "scale_lineweights": False,
                    "use_standard_scale": True,
                    "plot_style_sheet": "",
                    "style_sheet": "",
                    "window_lower_left": [0.0, 0.0, 0.0],
                    "window_upper_right": [10.0, 10.0, 0.0],
                }
        raise ValidationError(f"Layout not found: {layout_name}")

    def get_plot_capabilities(self) -> dict:
        return {
            "devices": ["DWG To PDF.pc3", "ZWCAD PDF.pc3"],
            "default_device": "DWG To PDF.pc3",
            "paper_sizes": ["A0", "A1", "A2", "A3", "A4"],
            "supported_extensions": ["pdf", "dwf", "dwfx", "dxf", "png", "jpg", "jpeg"],
            "note": "Fake adapter returns a fixed capability list.",
        }

    def preview_plot_scope(self, request: PlotScopeRequest) -> dict:
        scope_type = request.scope_type or "layout"
        if scope_type == "window":
            mn = request.window_lower_left or [0.0, 0.0, 0.0]
            mx = request.window_upper_right or [10.0, 10.0, 0.0]
            bounds = {"min": mn, "max": mx}
        elif scope_type == "extents":
            bounds = self.get_drawing_extents()
        elif scope_type == "display":
            bounds = self.get_current_view().get("bounds", {"min": [0, 0, 0], "max": [10, 10, 0]})
        else:
            bounds = {"min": [0.0, 0.0, 0.0], "max": [420.0, 297.0, 0.0]}
        return {
            "layout": request.layout_name or self.document.get("active_layout", "Model"),
            "scope_type": scope_type,
            "bounds": bounds,
            "drawing_extents": self.get_drawing_extents(),
            "clipping_risk": False,
            "layout_settings": self.get_layout_plot_settings(request.layout_name),
        }

    def get_current_view(self) -> dict:
        return {"type": "viewport", "center": [50.0, 50.0, 0.0], "height": 100.0, "width": 100.0, "bounds": {"min": [0, 0, 0], "max": [100, 100, 0]}, "twist_angle": 0.0}

    def get_drawing_extents(self) -> dict:
        bounds = [self._fake_bounds(e) for e in self.entities.values()]
        if not bounds:
            return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}
        min_vals = [min(b["min"][i] for b in bounds) for i in range(3)]
        max_vals = [max(b["max"][i] for b in bounds) for i in range(3)]
        return {"min": min_vals, "max": max_vals}

    def activate_layout(self, name: str) -> dict:
        if name not in {item["name"] for item in self.layouts}:
            raise ValidationError(f"Layout not found: {name}")
        for item in self.layouts:
            item["active"] = item["name"] == name
        self.document["active_layout"] = name
        return {"active_layout": name}

    def plot_layouts(
        self,
        layout_names: list[str],
        output_dir: str,
        plot_configuration: str | None,
        extension: str,
        scope_type: str | None = None,
        window_lower_left: list[float] | None = None,
        window_upper_right: list[float] | None = None,
        selected_handles: list[str] | None = None,
        center_plot: bool | None = None,
        fit_to_paper: bool | None = None,
        custom_scale: float | None = None,
        override_policy: str = "temporary",
    ) -> list[dict]:
        return [
            {
                "success": True,
                "layout": name,
                "file_path": str(Path(output_dir) / f"sample-{name}.{extension}"),
                "plot_configuration": plot_configuration or "DWG To PDF.pc3",
                "scope_applied": scope_type is not None,
            }
            for name in layout_names
        ]

    def export_drawing(self, base_file_path: str, extension: str) -> dict:
        return {"success": True, "base_file_path": base_file_path, "extension": extension.upper()}

    def verify_export_files(
        self,
        file_paths: list[str],
        layout_names: list[str] | None = None,
        min_size_bytes: int = 1024,
        expected_plot_range: dict[str, list[float]] | None = None,
    ) -> dict:
        results = []
        for raw_path in file_paths:
            path = Path(raw_path)
            item = {
                "path": str(path),
                "exists": path.exists(),
                "size_bytes": path.stat().st_size if path.exists() else 0,
                "extension": path.suffix.lower(),
                "layout_check": None,
                "size_check": None,
                "range_check": None,
                "signature_ok": False,
                "detected_format": None,
            }
            if item["exists"]:
                item["signature_ok"] = True
                item["detected_format"] = path.suffix.upper().lstrip(".") or "unknown"
                item["size_check"] = item["size_bytes"] >= min_size_bytes
                if layout_names is not None:
                    item["layout_check"] = any(layout in path.stem for layout in layout_names)
                if expected_plot_range is not None:
                    area = 0.0
                    mn = expected_plot_range.get("min", [0, 0, 0])
                    mx = expected_plot_range.get("max", [0, 0, 0])
                    if len(mn) >= 2 and len(mx) >= 2:
                        area = max(0.0, (mx[0] - mn[0]) * (mx[1] - mn[1]))
                    item["range_check"] = area > 0.0
            else:
                item["error"] = "file not found"
                item["size_check"] = False
                if layout_names is not None:
                    item["layout_check"] = False
                item["range_check"] = False
            results.append(item)
        existing = [r for r in results if r["exists"]]
        verified = [r for r in results if r.get("signature_ok") and r.get("size_check") and r.get("layout_check") is not False and r.get("range_check") is not False]
        return {
            "total": len(results),
            "existing": len(existing),
            "verified": len(verified),
            "missing": [r["path"] for r in results if not r["exists"]],
            "failed": [r["path"] for r in results if r["exists"] and r not in verified],
            "results": results,
        }

    @staticmethod
    def _name_matches(name: str, pattern: str | None) -> bool:
        if not pattern:
            return True
        regex = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern.strip())
        return re.fullmatch(regex, name, re.IGNORECASE | re.DOTALL) is not None

    def list_block_definitions(
        self,
        detail: bool,
        name_pattern: str | None = None,
        include_anonymous: bool = False,
        limit: int = 200,
    ) -> dict:
        matching = []
        anonymous_skipped = 0
        for block in self.block_definitions:
            name = block["name"]
            if not include_anonymous and name.startswith("*") and not block.get("is_layout"):
                anonymous_skipped += 1
                continue
            if self._name_matches(name, name_pattern):
                matching.append(copy.deepcopy(block))
        return {
            "blocks": matching[:limit],
            "total_definitions": len(self.block_definitions),
            "matching": len(matching),
            "anonymous_skipped": anonymous_skipped,
            "complete": True,
        }

    def _definition(self, name: str) -> dict[str, Any] | None:
        for block in self.block_definitions:
            if block["name"].lower() == name.lower():
                return block
        return None

    def get_block_definition_info(self, name: str) -> dict | None:
        block = self._definition(name)
        return copy.deepcopy(block) if block else None

    def rename_block(self, old_name: str, new_name: str) -> dict:
        block = self._definition(old_name)
        if block is None:
            raise ValidationError(f"Block not found: {old_name}")
        current = block["name"]
        block["name"] = new_name
        for entity in self.entities.values():
            if entity.get("block_name") == current:
                entity["block_name"] = new_name
        self.nested_blocks = {
            (new_name if parent == current else parent): {
                (new_name if child == current else child): count for child, count in kids.items()
            }
            for parent, kids in self.nested_blocks.items()
        }
        self.block_contents = {
            (new_name if parent == current else parent): [
                {**child, "block_name": new_name} if child["block_name"] == current else child for child in kids
            ]
            for parent, kids in self.block_contents.items()
        }
        return {"success": True, "old_name": current, "new_name": new_name}

    def _descendants(self, name: str) -> set[str]:
        seen: set[str] = set()
        pending = [name]
        while pending:
            current = pending.pop()
            if current.lower() in seen:
                continue
            seen.add(current.lower())
            pending.extend(self.nested_blocks.get(current, {}))
        return seen

    def plan_block_replacement(
        self,
        old_name: str,
        new_name: str,
        where: str,
        scope: str,
        layer: str | None,
        handles: list[str] | None,
        inside_blocks: list[str] | None,
    ) -> dict:
        wanted = old_name.lower()
        direct: dict[str, Any] = {"handles": [], "by_layer": {}, "with_attributes": 0, "skipped": []}
        nested: dict[str, Any] = {
            "containers": {},
            "instances": None,
            "complete": True,
            "excluded": {},
            "definitions_scanned": 0,
            "definitions_total": 0,
        }
        if where in ("direct", "all"):
            if handles:
                candidates = []
                for handle in handles:
                    entity = self.entities.get(handle)
                    if entity is None:
                        direct["skipped"].append({"handle": handle, "reason": "not found"})
                    elif entity.get("block_name", "").lower() != wanted:
                        direct["skipped"].append({"handle": handle, "reason": f"not a reference to '{old_name}'"})
                    else:
                        candidates.append(entity)
            else:
                if scope not in {"model", "paper", "all_layouts"}:
                    raise ValidationError(f"Unsupported scope: {scope}")
                candidates = [
                    entity
                    for entity in self.entities.values()
                    if entity.get("block_name", "").lower() == wanted
                    and not (scope == "model" and entity.get("layout") != "Model")
                    and not (scope == "paper" and entity.get("layout") == "Model")
                    and not (layer and entity["layer"].lower() != layer.lower())
                ]
            for entity in candidates:
                direct["handles"].append(entity["handle"])
                direct["by_layer"][entity["layer"]] = direct["by_layer"].get(entity["layer"], 0) + 1
                direct["with_attributes"] += 1 if entity.get("has_attributes") else 0
        if where in ("nested", "all"):
            names = list(inside_blocks) if inside_blocks else [
                block["name"] for block in self.block_definitions if not block["name"].startswith("*")
            ]
            nested["definitions_total"] = nested["definitions_scanned"] = len(names)
            forbidden = self._descendants(new_name)
            for name in names:
                inside = sum(c for child, c in self.nested_blocks.get(name, {}).items() if child.lower() == wanted)
                if not inside:
                    continue
                if name.lower() in forbidden:
                    nested["excluded"][name] = (
                        f"'{new_name}' is, or contains, this block; replacing here would make it contain itself"
                    )
                else:
                    nested["containers"][name] = inside
            counted = self.count_block_references("all_layouts", None, None, False, True)
            nested["instances"] = {
                name: counted["counts"].get(name, 0) + counted["nested"]["counts"].get(name, 0)
                for name in nested["containers"]
            }
        return {"direct": direct, "nested": nested}

    def replace_block_references(
        self,
        old_name: str,
        new_name: str,
        handles: list[str],
        containers: list[str],
    ) -> dict:
        result: dict[str, Any] = {"direct_replaced": 0, "nested_replaced": {}, "failed": []}
        for handle in handles:
            entity = self.entities.get(handle)
            if entity is None or entity.get("block_name", "").lower() != old_name.lower():
                result["failed"].append({"handle": handle, "error": f"no longer a reference to '{old_name}'"})
                continue
            entity["block_name"] = new_name
            result["direct_replaced"] += 1
        for container in containers:
            kids = self.nested_blocks.get(container, {})
            moved = 0
            for child in [c for c in kids if c.lower() == old_name.lower()]:
                moved += kids.pop(child)
            if moved:
                kids[new_name] = kids.get(new_name, 0) + moved
            for child in self.block_contents.get(container, []):
                if child["block_name"].lower() == old_name.lower():
                    child["block_name"] = new_name
            result["nested_replaced"][container] = moved
        return result

    def _contents(self, container: str) -> list[dict[str, Any]]:
        """Block references inside one definition; made up at the origin when only counts are known."""
        if container in self.block_contents:
            return self.block_contents[container]
        return [
            {"handle": f"{container}:{child}:{index}", "block_name": child, "layer": "0"}
            for child, count in self.nested_blocks.get(container, {}).items()
            for index in range(count)
        ]

    @staticmethod
    def _reference(data: dict[str, Any], with_attributes: bool = False) -> Reference:
        attributes = None
        if with_attributes:
            raw = data.get("attributes") or []
            pairs = raw.items() if isinstance(raw, dict) else [(item["tag"], item["text"]) for item in raw]
            attributes = tuple((str(tag).upper(), str(text)) for tag, text in pairs)

        def triple(key: str, default: tuple[float, float, float]) -> tuple[float, float, float]:
            value = list(data.get(key) or default) + [0.0, 0.0, 0.0]
            return (float(value[0]), float(value[1]), float(value[2]))

        return Reference(
            handle=str(data["handle"]),
            name=str(data.get("block_name") or "<unknown>"),
            layer=str(data.get("layer", "0")),
            insertion=triple("insertion_point", (0.0, 0.0, 0.0)),
            scale=triple("scale", (1.0, 1.0, 1.0)),
            rotation=float(data.get("rotation", 0.0)),
            normal=triple("normal", (0.0, 0.0, 1.0)),
            layout=str(data.get("layout", "Model")),
            is_array=bool(data.get("is_array", False)),
            attributes=attributes,
        )

    def set_reference_layers(self, changes: list[dict[str, Any]], layer: str, create_layer: bool = False) -> list[dict]:
        def spelling(name: str) -> str | None:
            return next((key for key in self.layers if key.lower() == name.lower()), None)

        key = spelling(layer)
        if key is None:
            if not create_layer:
                raise ValidationError(f"Layer not found: {layer}")
            key = layer
            self.layers[key] = {"name": layer, "color": 7, "linetype": "Continuous", "on": True, "locked": False, "frozen": False}
        results = []
        self.begin_undo()
        try:
            for change in changes:
                handle, container = str(change["handle"]), change.get("container")
                outcome: dict[str, Any] = {"handle": handle, "container": container}
                if container:
                    target = next((child for child in self._contents(container) if child["handle"] == handle), None)
                else:
                    target = self.entities.get(handle)
                old = str((target or {}).get("layer", "0"))
                if target is None or str(target.get("block_name", "")).lower() != str(change["block_name"]).lower():
                    outcome.update(success=False, error=f"No reference of block {change['block_name']} with handle {handle}.")
                elif self.layers.get(spelling(old) or "", {}).get("locked"):
                    outcome.update(success=False, error=f"Layer {old} is locked.")
                else:
                    target["layer"] = self.layers[key]["name"]
                    outcome.update(success=True, old_layer=old, new_layer=self.layers[key]["name"])
                results.append(outcome)
        finally:
            self.end_undo()
        return results

    def list_outlines(self, layer: str) -> dict:
        outlines, open_handles = [], []
        for item in self.outlines:
            if item["layer"].lower() != layer.lower():
                continue
            if not item.get("closed", True):
                open_handles.append(item["handle"])
                continue
            vertices = tuple((float(x), float(y)) for x, y in item["vertices"])
            bulges = tuple(float(value) for value in item.get("bulges") or [0.0] * len(vertices))
            outlines.append(
                Outline(
                    handle=item["handle"],
                    vertices=vertices,
                    bulges=bulges,
                    area=outline_area(vertices, bulges),
                    length=outline_length(vertices, bulges),
                    layer=item["layer"],
                )
            )
        return {"outlines": outlines, "open": open_handles, "not_supported": {}}

    @staticmethod
    def _attribute_records(reference: dict[str, Any]) -> list[dict[str, Any]]:
        """The stored attribute records of one block reference (changed in place when text is replaced)."""
        raw = reference.get("attributes") or []
        if isinstance(raw, dict):
            raw = [{"tag": tag, "text": text, "handle": f"{reference['handle']}:{tag}"} for tag, text in raw.items()]
            reference["attributes"] = raw
        return [item for item in raw if not item.get("constant")]

    def _text_records(self, where: str, inside_blocks: list[str] | None, scope: str) -> tuple[list[dict], dict[str, int]]:
        """Every text record with where it lives: (records, placed copies per container)."""

        def in_scope(layout: str) -> bool:
            return scope == "all_layouts" or (layout == "Model") == (scope == "model")

        records: list[dict] = []
        instances: dict[str, int] = {}
        if where in {"direct", "all"}:
            for item in self.labels:
                if in_scope(str(item.get("layout", "Model"))):
                    records.append({"record": item, "kind": item.get("kind", "text"), "container": None, "tag": None, "layer": item["layer"], "position": item.get("position"), "in_xref": False, "layout": str(item.get("layout", "Model")), "owner": None})
            for entity in self.entities.values():
                if entity["entity_type"] != "block_reference" or not in_scope(str(entity.get("layout", "Model"))):
                    continue
                for item in self._attribute_records(entity):
                    records.append({"record": item, "kind": "attribute", "container": None, "tag": str(item["tag"]).upper(), "layer": item.get("layer", entity.get("layer", "0")), "position": item.get("position") or entity.get("insertion_point"), "in_xref": False, "layout": str(entity.get("layout", "Model")), "owner": str(entity["handle"])})
        if where in {"nested", "all"}:
            wanted = pattern_matcher(inside_blocks) if inside_blocks else None
            for container in sorted(set(self.block_texts) | set(self.block_contents) | set(self.nested_blocks)):
                if wanted is not None and not wanted(container):
                    continue
                sources = self.block_placement_sources(scope, [container])
                placed, _ = expand_placements(
                    sources["top"], sources["definitions"], lambda name, container=container: name.lower() == container.lower()
                )
                if not placed:
                    continue  # a block that is not placed shows no labels
                in_xref = bool((self._definition(container) or {}).get("is_xref")) or any(item.in_xref for item in placed)
                before = len(records)
                for item in self.block_texts.get(container, []):
                    records.append({"record": item, "kind": item.get("kind", "text"), "container": container, "tag": None, "layer": item["layer"], "position": item.get("position"), "in_xref": in_xref, "layout": None, "owner": None})
                for child in self._contents(container):
                    for item in self._attribute_records(child):
                        records.append({"record": item, "kind": "attribute", "container": container, "tag": str(item["tag"]).upper(), "layer": item.get("layer", child.get("layer", "0")), "position": item.get("position") or child.get("insertion_point"), "in_xref": in_xref, "layout": None, "owner": str(child["handle"])})
                if len(records) > before:
                    instances[container] = len(placed)
        return records, instances

    def list_text_objects(
        self, where: str, layer: str | None, inside_blocks: list[str] | None, scope: str
    ) -> dict:
        if where not in {"direct", "nested", "all"}:
            raise ValidationError(f"Unsupported where: {where}")
        if scope not in {"model", "paper", "all_layouts"}:
            raise ValidationError(f"Unsupported scope: {scope}")
        records, instances = self._text_records(where, inside_blocks, scope)
        objects = []
        for item in records:
            if layer and str(item["layer"]).lower() != layer.lower():
                continue
            position = item["position"]
            objects.append(
                {
                    "handle": str(item["record"]["handle"]),
                    "kind": item["kind"],
                    "raw": str(item["record"]["text"]),
                    "layer": str(item["layer"]),
                    "container": item["container"],
                    "tag": item["tag"],
                    "position": tuple(float(value) for value in position) if position else None,
                    "in_xref": item["in_xref"],
                    # Layout of a text placed directly; handle of the block reference an attribute belongs to.
                    "layout": item["layout"],
                    "owner": item["owner"],
                }
            )
        used = {item["container"] for item in objects if item["container"]}
        return {
            "objects": objects,
            "instances": {name: count for name, count in instances.items() if name in used},
            "complete": True,
        }

    def set_text_values(self, changes: list[dict[str, Any]]) -> list[dict]:
        records, _ = self._text_records("all", None, "all_layouts")
        # Texts of blocks that are not placed can still be addressed by handle.
        by_handle = {str(item["handle"]): {"record": item, "layer": item["layer"]} for items in self.block_texts.values() for item in items}
        by_handle.update({str(item["record"]["handle"]): item for item in records})
        results = []
        self.begin_undo()
        try:
            for change in changes:
                handle = str(change["handle"])
                outcome: dict[str, Any] = {"handle": handle}
                found = by_handle.get(handle)
                layer_key = next((key for key in self.layers if found and key.lower() == str(found["layer"]).lower()), None)
                if found is None:
                    outcome.update(success=False, error=f"Entity handle not found: {handle}")
                elif str(found["record"]["text"]) != change["old"]:
                    outcome.update(success=False, error="The text changed since it was read; preview again.")
                elif layer_key is not None and self.layers[layer_key].get("locked"):
                    outcome.update(success=False, error=f"Layer {found['layer']} is locked.")
                else:
                    found["record"]["text"] = change["new"]
                    outcome.update(success=True)
                results.append(outcome)
        finally:
            self.end_undo()
        return results

    def block_extents(self, names: list[str]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name in names:
            block = self._definition(name) or {}
            extents = block.get("extents")
            result[name] = (
                ((float(extents[0][0]), float(extents[0][1])), (float(extents[1][0]), float(extents[1][1])))
                if extents
                else None
            )
        return result

    @staticmethod
    def _sum_lengths(items: list[dict[str, Any]], matches: Any) -> tuple[dict, dict]:
        layers: dict[str, dict[str, Any]] = {}
        curves: dict[str, int] = {}
        for item in items:
            if matches is not None and not matches(item["layer"]):
                continue
            if item["type"] in {"spline", "ellipse", "mline", "helix"}:
                curves[item["layer"]] = curves.get(item["layer"], 0) + 1
                continue
            entry = layers.setdefault(item["layer"], {"objects": 0, "length": 0.0})
            entry["objects"] += 1
            entry["length"] += float(item["length"])
        return layers, curves

    def measure_direct_lengths(self, layer_pattern: str | None) -> dict:
        matches = pattern_matcher([layer_pattern]) if layer_pattern else None
        layers, curves = self._sum_lengths(self.linear, matches)
        return {"layers": layers, "curves": curves, "complete": True}

    def definition_lengths(self, scope: str) -> dict:
        definitions = {}
        for name, items in self.block_linear.items():
            layers, curves = self._sum_lengths(items, None)
            definitions[name] = {"layers": layers, "curves": curves}
        return {"definitions": definitions, "complete": True}

    def draw_table(
        self,
        insertion: list[float],
        rows: list[list[str]],
        layer: str,
        text_height: float,
        column_widths: list[float],
        row_height: float,
        symbols: list[str | None] | None = None,
    ) -> dict:
        key = next((name for name in self.layers if name.lower() == layer.lower()), None)
        if key is None:
            key = layer
            self.layers[key] = {"name": layer, "color": 7, "linetype": "Continuous", "on": True, "locked": False, "frozen": False}
        x, y, z = (float(value) for value in insertion)
        symbol_handles: list[str] = []
        failed: list[dict[str, str]] = []
        self.begin_undo()
        try:
            handle = str(next(self._handles))
            for index, name in enumerate(symbols or []):
                if not name:
                    continue
                if name in self.uninsertable:
                    failed.append({"block_name": name, "error": "The block cannot be placed."})
                    continue
                sample = str(next(self._handles))
                self.entities[sample] = {
                    "handle": sample,
                    "object_name": "AcDbBlockReference",
                    "entity_type": "block_reference",
                    "layer": self.layers[key]["name"],
                    "layout": "Model",
                    "block_name": name,
                    "has_attributes": False,
                    "insertion_point": [x + column_widths[0] / 2, y - row_height * (index + 0.5), z],
                }
                symbol_handles.append(sample)
            self.tables.append(
                {
                    "handle": handle,
                    "insertion": (x, y, z),
                    "rows": [list(row) for row in rows],
                    "layer": self.layers[key]["name"],
                    "text_height": text_height,
                    "column_widths": list(column_widths),
                    "row_height": row_height,
                    "symbols": list(symbols) if symbols else None,
                }
            )
        finally:
            self.end_undo()
        return {
            "handle": handle,
            "symbol_handles": symbol_handles,
            "symbols_failed": failed,
            "width": float(sum(column_widths)),
            "height": float(row_height * len(rows)),
        }

    def drawing_units(self) -> int:
        return int(self.units)

    def release_readings(self) -> None:
        self.readings_released += 1

    def _open_drawing(self, document: str) -> "FakeCadAdapter":
        """The adapter that holds the open drawing called ``document`` (full path, or name)."""

        def same(left: str, right: str) -> bool:
            return left.replace("\\", "/").lower() == right.replace("\\", "/").lower()

        holders = [self, *self.revisions.values()]
        for field in ("full_name", "name"):
            found = [holder for holder in holders if same(str(holder.document.get(field, "")), document)]
            if len(found) == 1:
                return found[0]
        raise ValidationError(f"Document is not open, or its name is not unique: {document}")

    def block_placement_sources(
        self, scope: str, name_patterns: list[str], with_attributes: bool = False, document: str | None = None
    ) -> dict:
        if document is not None:
            holder = self._open_drawing(document)
            if holder is not self:
                return holder.block_placement_sources(scope, name_patterns, with_attributes)
        if scope not in {"model", "paper", "all_layouts"}:
            raise ValidationError(f"Unsupported scope: {scope}")
        containers = sorted(set(self.nested_blocks) | set(self.block_contents))
        children = {name: [child["block_name"] for child in self._contents(name)] for name in containers}
        if name_patterns:
            relevant = {name.lower() for name in relevant_blocks(children, pattern_matcher(name_patterns))}
            matcher = pattern_matcher(name_patterns)

            def needed(name: str) -> bool:
                return name.lower() in relevant or matcher(name)
        else:

            def needed(name: str) -> bool:
                return True

        top = []
        for entity in self.entities.values():
            if entity["entity_type"] != "block_reference":
                continue
            if scope == "model" and entity.get("layout") != "Model":
                continue
            if scope == "paper" and entity.get("layout") == "Model":
                continue
            reference = self._reference(entity, with_attributes)
            if needed(reference.name):
                top.append(reference)
        definitions = {}
        defined = [str(block["name"]) for block in self.block_definitions if not block.get("is_layout")]
        known = {name.lower(): name for name in [*defined, *containers]}
        for name in sorted(known.values()):
            if not needed(name):
                continue
            block = self._definition(name) or {}
            origin = list(block.get("origin") or (0.0, 0.0, 0.0))
            definitions[name] = Definition(
                name=name,
                origin=(float(origin[0]), float(origin[1]), float(origin[2])),
                is_xref=bool(block.get("is_xref", False)),
                references=tuple(
                    self._reference(child, with_attributes)
                    for child in (self._contents(name) if name in containers else [])
                    if needed(child["block_name"])
                ),
            )
        return {"top": top, "definitions": definitions, "complete": True, "definitions_scanned": len(containers)}

    def _top_level_block_counts(
        self, scope: str, layer: str | None
    ) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
        if scope not in {"model", "paper", "all_layouts"}:
            raise ValidationError(f"Unsupported scope: {scope}")
        counts: dict[str, int] = {}
        layers: dict[str, dict[str, int]] = {}
        for entity in self.entities.values():
            if entity["entity_type"] != "block_reference":
                continue
            if scope == "model" and entity.get("layout") != "Model":
                continue
            if scope == "paper" and entity.get("layout") == "Model":
                continue
            if layer and entity["layer"].lower() != layer.lower():
                continue
            name = entity.get("block_name") or "<unknown>"
            counts[name] = counts.get(name, 0) + 1
            by = layers.setdefault(name, {})
            by[entity["layer"]] = by.get(entity["layer"], 0) + 1
        return counts, layers

    def count_block_references(
        self,
        scope: str,
        name_pattern: str | None,
        layer: str | None,
        by_layer: bool,
        include_nested: bool,
    ) -> dict:
        all_counts, all_layers = self._top_level_block_counts(scope, layer)
        counts = {n: c for n, c in all_counts.items() if self._name_matches(n, name_pattern)}
        result: dict[str, Any] = {"counts": counts, "complete": True}
        if by_layer:
            result["layers"] = {n: all_layers[n] for n in counts}
        if include_nested:
            nested: dict[str, int] = {}

            def expand(name: str, times: int, trail: frozenset[str]) -> None:
                if name in trail:
                    return
                for child, per_instance in self.nested_blocks.get(name, {}).items():
                    nested[child] = nested.get(child, 0) + times * per_instance
                    expand(child, times * per_instance, trail | {name})

            for name, found in all_counts.items():
                expand(name, found, frozenset())
            result["nested"] = {
                "counts": {n: c for n, c in nested.items() if self._name_matches(n, name_pattern)},
                "complete": True,
                "definitions_scanned": len(self.nested_blocks),
            }
        return result

    def list_block_references(self, scope: str, block_name: str | None, has_attributes: bool | None, limit: int) -> list[dict]:
        query = EntityQuerySpec(scope=scope, entity_type="block_reference", block_name=block_name, limit=limit)
        results = self.query_entities(query)
        if has_attributes is not None:
            results = [item for item in results if bool(item.get("has_attributes")) == has_attributes]
        return results

    def get_block_attributes(self, handles: list[str]) -> list[dict]:
        results = []
        for handle in handles:
            try:
                entity = self._entity(handle)
                if entity["entity_type"] != "block_reference":
                    raise ValidationError("not a block reference")
                results.append({"success": True, "handle": handle, "block_name": entity["block_name"], "attributes": copy.deepcopy(entity.get("attributes", []))})
            except Exception as exc:
                results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def update_block_attributes(self, updates: list[dict[str, Any]]) -> list[dict]:
        results = []
        for update in updates:
            handle = str(update["handle"])
            try:
                entity = self._entity(handle)
                requested = {str(k).upper(): str(v) for k, v in update["attributes"].items()}
                changed = []
                unmatched = set(requested)
                for attr in entity.get("attributes", []):
                    tag = attr["tag"].upper()
                    if tag in requested:
                        old = attr["text"]
                        attr["text"] = requested[tag]
                        changed.append({"tag": tag, "old_value": old, "new_value": requested[tag]})
                        unmatched.discard(tag)
                results.append({"success": True, "handle": handle, "block_name": entity["block_name"], "changed": changed, "unmatched_tags": sorted(unmatched), "verified_attributes": copy.deepcopy(entity.get("attributes", []))})
            except Exception as exc:
                results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def insert_blocks(self, blocks: list[dict[str, Any]]) -> list[dict]:
        results = []
        for index, item in enumerate(blocks):
            handle = str(next(self._handles))
            attributes = [{"tag": tag, "text": str(value), "handle": "", "constant": False} for tag, value in item.get("attributes", {}).items()]
            self.entities[handle] = {
                "handle": handle,
                "object_name": "AcDbBlockReference",
                "entity_type": "block_reference",
                "layer": item.get("layer", "0"),
                "layout": "Model",
                "block_name": item["name"],
                "has_attributes": bool(attributes),
                "attributes": attributes,
                "insertion_point": item["insertion_point"],
            }
            results.append({"success": True, "index": index, "handle": handle, "block_name": item["name"]})
        return results

    def begin_undo(self) -> None:
        self.undo_depth += 1

    def end_undo(self) -> None:
        self.undo_depth = max(0, self.undo_depth - 1)
