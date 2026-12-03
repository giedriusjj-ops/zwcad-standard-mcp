from __future__ import annotations

import itertools
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from zwcad_standard_mcp.adapters.base import CadAdapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.errors import (
    BatchLimitError,
    ReadOnlyDocumentError,
    ValidationError,
    WriteDisabledError,
)
from zwcad_standard_mcp.models import (
    BlockAttributePatch,
    EntityCreateSpec,
    EntityPropertyPatch,
    EntityQuerySpec,
    LayerSpec,
    PlotScopeRequest,
    TransformRequest,
)
from zwcad_standard_mcp.paths import PathPolicy, check_block_name, safe_extension
from zwcad_standard_mcp.permissions.policy import PermissionLevel
from zwcad_standard_mcp.permissions_bridge import require_permission

from .lighting_service import collect_placements


# In-memory batch job registry. Jobs are transient; they live only as long as the
# MCP server process. For long-running folder workflows the skill calls
# create_batch_job with files and polls get_batch_job_status.
_BATCH_JOBS: dict[str, dict[str, Any]] = {}
_BATCH_JOB_LOCK = threading.Lock()
_BATCH_JOB_SEQ = itertools.count(1)
_BATCH_OPERATIONS = frozenset({"plot_pdf"})
_PLOT_OVERRIDE_POLICIES = frozenset({"temporary", "persistent"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_job_id() -> str:
    return f"JOB{next(_BATCH_JOB_SEQ):03d}"


def _update_job(job_id: str, **kwargs: Any) -> None:
    with _BATCH_JOB_LOCK:
        job = _BATCH_JOBS.get(job_id)
        if job is None:
            return
        job.update(kwargs)
        job["updated_at"] = _utc_now()


def _execute_batch_job(
    job_id: str,
    settings: Any,
    files: list[str],
    operation: str,
    output_dir: str | None,
    config: dict[str, Any] | None,
) -> None:
    """Background worker: open each file, run the operation, close it.

    Uses a fresh COM adapter instance because COM apartment affinity prevents
    reusing the adapter that was created in the MCP server thread. This worker
    calls adapter methods directly: the user already confirmed the batch when
    calling create_batch_job with confirm=true, so we avoid nested permission
    gates and blocking UI prompts inside the background thread.
    """
    from zwcad_standard_mcp.adapters.com import ComCadAdapter
    import pythoncom

    # Each background worker owns a separate COM apartment.  Without this,
    # the first COM call can fail before the job state is updated, leaving a
    # batch job indefinitely reported as running at 0%.
    pythoncom.CoInitialize()
    adapter = ComCadAdapter(
        prog_id=settings.prog_id if hasattr(settings, "prog_id") else "ZWCAD.Application",
        auto_start=getattr(settings, "auto_start_cad", False),
    )
    cfg = config or {}
    out_dir = output_dir or ""
    results: list[dict[str, Any]] = []

    _update_job(job_id, status="running", started_at=_utc_now())

    failed_count = 0
    for index, file_path in enumerate(files, start=1):
        file_result: dict[str, Any] = {
            "index": index,
            "file_path": file_path,
            "success": False,
            "outputs": [],
            "error": None,
        }
        doc_name: str | None = None
        try:
            open_data = adapter.open_document(file_path, read_only=True)
            doc_name = open_data["name"]

            if operation == "plot_pdf":
                layouts = adapter.list_layouts()
                layout_names = [lo["name"] for lo in layouts if not lo.get("model_space")]
                if not layout_names:
                    raise ValidationError("No paper layouts found; nothing to plot.")
                plot_cfg = cfg.get("plot_configuration")
                ext = cfg.get("extension", "pdf")
                plot_results = adapter.plot_layouts(
                    layout_names=layout_names,
                    output_dir=out_dir,
                    plot_configuration=plot_cfg,
                    extension=ext,
                )
                file_result["outputs"] = plot_results
                if any(not r.get("success") for r in plot_results):
                    raise ValidationError("one or more layouts failed to plot")

            file_result["success"] = True
        except Exception as exc:
            file_result["error"] = str(exc)
            failed_count += 1
        finally:
            if doc_name:
                try:
                    adapter.close_document(doc_name, save_changes=False)
                except Exception as close_exc:
                    if file_result["error"] is None:
                        file_result["error"] = f"close failed: {close_exc}"
                        failed_count += 1
            _update_job(job_id, finished=index, failed=failed_count)
            results.append(file_result)

    status = "completed" if failed_count == 0 else "completed_with_errors"
    _update_job(job_id, status=status, finished=len(files), failed=failed_count, results=results, completed_at=_utc_now())


class CadService:
    """User-scenario-oriented operations with safe defaults and structured previews."""

    def __init__(self, adapter: CadAdapter, settings: Settings) -> None:
        self.adapter = adapter
        self.settings = settings
        self.paths = PathPolicy(settings.allowed_dirs)

    def _limit(self, items: list[Any], label: str) -> None:
        if len(items) > self.settings.max_batch_size:
            raise BatchLimitError(
                f"{label} contains {len(items)} items; maximum is {self.settings.max_batch_size}."
            )

    def _require_write_enabled(self) -> None:
        # Server-side switch set by the operator. Unlike the per-call confirm
        # flags, the calling model cannot turn this on.
        if not self.settings.allow_write:
            raise WriteDisabledError(
                "Write operations are disabled. Set ZWCAD_MCP_ALLOW_WRITE=true in the "
                "server environment and restart the server to enable them."
            )

    def _ensure_write(self) -> None:
        # The write switch and per-call confirmation are checked before this
        # method runs. Here we only guard against read-only documents.
        document = self.adapter.get_current_document()
        if document.get("readonly"):
            raise ReadOnlyDocumentError("The active drawing is read-only.")

    @staticmethod
    def _summary(results: list[dict]) -> dict:
        success_count = sum(1 for item in results if item.get("success"))
        return {
            "total": len(results),
            "success_count": success_count,
            "failure_count": len(results) - success_count,
            "results": results,
        }

    def diagnose_cad(self) -> dict:
        result = self.adapter.diagnose()
        result["server_policy"] = {
            "permission_model": "server write switch + folder allowlist + per-call confirm",
            "allow_write": self.settings.allow_write,
            "allowed_dirs": self.paths.roots,
            "write_requires_confirm": True,
            "delete_requires_second_confirm": True,
            "save_requires_path_and_confirm": True,
            "adapter": self.settings.adapter,
            "max_batch_size": self.settings.max_batch_size,
            "max_query_results": self.settings.max_query_results,
        }
        return result

    def get_app_info(self) -> dict:
        return {"success": True, "data": self.adapter.get_app_info()}

    def get_current_document(self) -> dict:
        return {"success": True, "data": self.adapter.get_current_document()}

    def list_documents(self) -> dict:
        documents = self.adapter.list_documents()
        return {"success": True, "count": len(documents), "data": documents}

    def activate_document(self, name: str) -> dict:
        return {"success": True, "data": self.adapter.activate_document(name)}

    def scan_cad_folder(self, path: str, recursive: bool = False) -> dict:
        root = self.paths.check(path, "path")
        return {"success": True, "data": self.adapter.scan_cad_folder(str(root), recursive)}

    def open_document(
        self,
        path: str,
        read_only: bool = False,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        target = self.paths.check_cad_file(path, "path")
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "path": str(target),
                "read_only": read_only,
            }
        # Opening does not modify a drawing, but ZWCAD may auto-load scripts that
        # sit next to it, so it is limited to allowed folders and confirmed.
        rejection = require_permission(PermissionLevel.OPEN, confirm=confirm, operation="open_document")
        if rejection:
            return rejection
        return {"success": True, "dry_run": False, "data": self.adapter.open_document(str(target), read_only)}

    def close_document(
        self,
        name: str,
        save_changes: bool = False,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "name": name,
                "save_changes": save_changes,
            }
        if save_changes:
            self._require_write_enabled()
        # Closing may discard unsaved changes, so treat as MODIFY.
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="close_document")
        if rejection:
            return rejection
        return {"success": True, "dry_run": False, "data": self.adapter.close_document(name, save_changes)}

    def create_batch_job(
        self,
        total: int,
        files: list[str] | None = None,
        operation: str = "plot_pdf",
        output_dir: str | None = None,
        config: dict[str, Any] | None = None,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        if total <= 0:
            raise ValidationError("total must be greater than 0.")
        if files is not None and len(files) != total:
            total = len(files)

        if files:
            if operation not in _BATCH_OPERATIONS:
                raise ValidationError(
                    f"Unsupported batch operation: {operation}. "
                    f"Supported: {', '.join(sorted(_BATCH_OPERATIONS))}"
                )
            self._limit(files, "files")
            files = [
                str(self.paths.check_cad_file(item, f"files[{index}]"))
                for index, item in enumerate(files)
            ]
            if not output_dir:
                raise ValidationError("output_dir is required when files are provided.")
            output_dir = str(self.paths.check(output_dir, "output_dir"))
            config = dict(config or {})
            config["extension"] = safe_extension(config.get("extension", "pdf"), "config.extension")

        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "total": total,
                "files": files or [],
                "operation": operation,
                "output_dir": output_dir,
            }

        # A batch job that actually executes operations is a mutating workflow.
        if files:
            rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="create_batch_job")
            if rejection:
                return rejection

        job_id = _new_job_id()
        job = {
            "job_id": job_id,
            "status": "pending",
            "total": total,
            "finished": 0,
            "failed": 0,
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
            "files": files or [],
            "operation": operation,
            "output_dir": output_dir,
            "config": config or {},
            "results": [],
        }
        with _BATCH_JOB_LOCK:
            _BATCH_JOBS[job_id] = job

        if files:
            thread = threading.Thread(
                target=_execute_batch_job,
                args=(job_id, self.settings, files, operation, output_dir, config),
                daemon=True,
            )
            thread.start()

        return {"success": True, "dry_run": False, "job_id": job_id, "status": job["status"], "total": total}

    def get_batch_job_status(self, job_id: str) -> dict:
        with _BATCH_JOB_LOCK:
            job = _BATCH_JOBS.get(job_id)
        if job is None:
            raise ValidationError(f"Batch job not found: {job_id}")
        return {
            "success": True,
            "data": {
                "job_id": job["job_id"],
                "status": job["status"],
                "total": job["total"],
                "finished": job["finished"],
                "failed": job["failed"],
                "progress_percent": round((job["finished"] / job["total"]) * 100, 1) if job["total"] else 0,
                "created_at": job["created_at"],
                "updated_at": job["updated_at"],
                "operation": job["operation"],
                "output_dir": job["output_dir"],
            },
        }

    def get_plot_capabilities(self) -> dict:
        return {"success": True, "data": self.adapter.get_plot_capabilities()}

    def preview_plot_scope(self, request: PlotScopeRequest) -> dict:
        return {"success": True, "data": self.adapter.preview_plot_scope(request)}

    def get_current_view(self) -> dict:
        return {"success": True, "data": self.adapter.get_current_view()}

    def get_drawing_extents(self) -> dict:
        return {"success": True, "data": self.adapter.get_drawing_extents()}

    def save_document(self, file_path: str | None, confirm: bool) -> dict:
        self._require_write_enabled()
        target = self.paths.check_cad_file(file_path, "file_path") if file_path else None
        rejection = require_permission(
            PermissionLevel.SAVE, confirm=confirm, file_path=file_path, operation="save_document"
        )
        if rejection:
            return rejection
        self._ensure_write()
        if target is not None and target.exists() and not target.is_file():
            raise ValidationError(f"Save target is not a file: {target}")
        result = self.adapter.save_document(str(target) if target is not None else None)
        return {"success": True, "data": result}

    def audit_drawing(self, sample_limit: int = 30) -> dict:
        safe_limit = min(max(0, sample_limit), 100)
        return {"success": True, "data": self.adapter.audit_drawing(safe_limit)}

    def list_layers(self, detail: bool = True) -> dict:
        layers = self.adapter.list_layers(detail)
        return {"success": True, "count": len(layers), "data": layers}

    def ensure_layers(self, layers: list[LayerSpec], dry_run: bool = True, confirm: bool = False) -> dict:
        self._limit(layers, "layers")
        existing = {item["name"].lower(): item for item in self.adapter.list_layers(detail=True)}
        plan = []
        for spec in layers:
            current = existing.get(spec.name.lower())
            desired = spec.model_dump(exclude_none=True)
            if current is None:
                plan.append({"name": spec.name, "operation": "create", "desired": desired})
                continue
            changes = {
                key: value
                for key, value in desired.items()
                if key != "name" and current.get(key) != value
            }
            plan.append(
                {
                    "name": spec.name,
                    "operation": "update" if changes else "unchanged",
                    "changes": changes,
                    "current": current,
                }
            )
        if dry_run:
            return {"success": True, "dry_run": True, "planned": plan}
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="ensure_layers")
        if rejection:
            return rejection
        self._ensure_write()
        return {"success": True, "dry_run": False, **self._summary(self.adapter.ensure_layers(layers))}

    def get_selected_entities(self, limit: int = 200) -> dict:
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        entities = self.adapter.get_selected_entities(safe_limit)
        handles = [item["handle"] for item in entities if item.get("handle")]
        spaces = {item.get("space", "unknown") for item in entities}
        bounds = [item["bounding_box"] for item in entities if item.get("bounding_box")]
        merged = None
        if bounds:
            min_vals = [float("inf"), float("inf"), float("inf")]
            max_vals = [float("-inf"), float("-inf"), float("-inf")]
            for box in bounds:
                mn = box.get("min", [0, 0, 0])
                mx = box.get("max", [0, 0, 0])
                for i in range(3):
                    min_vals[i] = min(min_vals[i], float(mn[i]) if i < len(mn) else 0.0)
                    max_vals[i] = max(max_vals[i], float(mx[i]) if i < len(mx) else 0.0)
            merged = {"min": min_vals, "max": max_vals}
        return {
            "success": True,
            "count": len(entities),
            "truncated": len(entities) >= safe_limit,
            "empty": len(entities) == 0,
            "space": list(spaces)[0] if len(spaces) == 1 else ("mixed" if spaces else "unknown"),
            "handles": handles,
            "merged_bounding_box": merged,
            "data": entities,
        }

    def query_entities(self, query: EntityQuerySpec) -> dict:
        query.limit = min(query.limit, self.settings.max_query_results)
        entities = self.adapter.query_entities(query)
        return {
            "success": True,
            "count": len(entities),
            "truncated": len(entities) >= query.limit,
            "data": entities,
        }

    def get_entity_details(self, handles: list[str]) -> dict:
        self._limit(handles, "handles")
        return {"success": True, **self._summary(self.adapter.get_entity_details(handles))}

    def update_entity_properties(self, patch: EntityPropertyPatch, dry_run: bool = True, confirm: bool = False) -> dict:
        self._limit(patch.handles, "handles")
        properties = patch.model_dump(exclude={"handles"}, exclude_none=True)
        current = self.adapter.get_entity_details(patch.handles)
        plan = []
        for item in current:
            if not item.get("success"):
                plan.append(item)
                continue
            changes = {}
            for key, value in properties.items():
                current_key = {
                    "layer": "layer",
                    "color": "Color",
                    "linetype": "Linetype",
                    "linetype_scale": "LinetypeScale",
                    "lineweight": "Lineweight",
                    "visible": "visible",
                }[key]
                if item.get(current_key) != value:
                    changes[key] = {"from": item.get(current_key), "to": value}
            plan.append({"success": True, "handle": item["handle"], "changes": changes})
        if dry_run:
            return {"success": True, "dry_run": True, "planned": plan}
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="update_entity_properties")
        if rejection:
            return rejection
        self._ensure_write()
        results = self.adapter.update_entity_properties(patch.handles, properties)
        return {"success": True, "dry_run": False, **self._summary(results)}

    def normalize_selected_entities(
        self,
        target_layer: str | None,
        set_color_bylayer: bool,
        set_linetype_bylayer: bool,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        selected = self.adapter.get_selected_entities(self.settings.max_batch_size)
        if not selected:
            raise ValidationError("No preselected entities were found in ZWCAD.")
        handles = [item["handle"] for item in selected if item.get("handle")]
        properties: dict[str, Any] = {}
        if target_layer:
            properties["layer"] = target_layer
        if set_color_bylayer:
            properties["color"] = 256
        if set_linetype_bylayer:
            properties["linetype"] = "ByLayer"
        if not properties:
            raise ValidationError("No normalization properties were requested.")
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "selected_count": len(handles),
                "target_properties": properties,
                "entities": selected,
            }
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="normalize_selected_entities")
        if rejection:
            return rejection
        self._ensure_write()
        if target_layer:
            existing = {item["name"].lower() for item in self.adapter.list_layers(detail=False)}
            if target_layer.lower() not in existing:
                self.adapter.ensure_layers([LayerSpec(name=target_layer)])
        results = self.adapter.update_entity_properties(handles, properties)
        return {"success": True, "dry_run": False, **self._summary(results)}

    def transform_entities(self, request: TransformRequest, dry_run: bool = True, confirm: bool = False) -> dict:
        self._limit(request.handles, "handles")
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "action": request.action,
                "params": request.params,
                "entities": self.adapter.get_entity_details(request.handles),
            }
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="transform_entities")
        if rejection:
            return rejection
        self._ensure_write()
        results = self.adapter.transform_entities(request.action, request.handles, request.params)
        return {"success": True, "dry_run": False, **self._summary(results)}

    def delete_entities(self, handles: list[str], dry_run: bool = True, confirm: bool = False, second_confirm: bool = False) -> dict:
        self._limit(handles, "handles")
        current = self.adapter.get_entity_details(handles)
        if dry_run:
            return {"success": True, "dry_run": True, "entities_to_delete": current}
        self._require_write_enabled()
        rejection = require_permission(
            PermissionLevel.DELETE, confirm=confirm, second_confirm=second_confirm, operation="delete_entities"
        )
        if rejection:
            return rejection
        self._ensure_write()
        results = self.adapter.delete_entities(handles)
        return {"success": True, "dry_run": False, **self._summary(results)}

    def create_entities(self, entities: list[EntityCreateSpec], dry_run: bool = True, confirm: bool = False) -> dict:
        self._limit(entities, "entities")
        for index, item in enumerate(entities):
            if item.entity_type == "block" and "name" in item.params:
                check_block_name(item.params["name"], f"entities[{index}].params.name")
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "entity_count": len(entities),
                "planned": [item.model_dump() for item in entities],
            }
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="create_entities")
        if rejection:
            return rejection
        self._ensure_write()
        results = self.adapter.create_entities(entities)
        return {"success": True, "dry_run": False, **self._summary(results)}

    def list_layouts(self) -> dict:
        layouts = self.adapter.list_layouts()
        return {"success": True, "count": len(layouts), "data": layouts}

    def get_layout_plot_settings(self, layout_name: str | None = None) -> dict:
        return {"success": True, "data": self.adapter.get_layout_plot_settings(layout_name)}

    def activate_layout(self, name: str) -> dict:
        return {"success": True, "data": self.adapter.activate_layout(name)}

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
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        self._limit(layout_names, "layout_names")
        output = self.paths.check(output_dir, "output_dir")
        extension = safe_extension(extension)
        if override_policy not in _PLOT_OVERRIDE_POLICIES:
            raise ValidationError(
                f"override_policy must be one of: {', '.join(sorted(_PLOT_OVERRIDE_POLICIES))}"
            )
        available = {item["name"] for item in self.adapter.list_layouts()}
        missing = [name for name in layout_names if name not in available]
        if missing:
            raise ValidationError(f"Unknown layouts: {', '.join(missing)}")
        if dry_run:
            document = self.adapter.get_current_document()
            stem = Path(document.get("name") or "drawing").stem
            planned = [
                {
                    "layout": name,
                    "file_path": str(output / f"{stem}-{name}.{extension}"),
                    "scope_type": scope_type,
                }
                for name in layout_names
            ]
            return {"success": True, "dry_run": True, "planned": planned}
        if override_policy != "temporary":
            # Keeping the changed plot settings modifies the drawing.
            self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="plot_layouts")
        if rejection:
            return rejection
        self._ensure_write()
        results = self.adapter.plot_layouts(
            layout_names,
            str(output),
            plot_configuration,
            extension,
            scope_type=scope_type,
            window_lower_left=window_lower_left,
            window_upper_right=window_upper_right,
            selected_handles=selected_handles,
            center_plot=center_plot,
            fit_to_paper=fit_to_paper,
            custom_scale=custom_scale,
            override_policy=override_policy,
        )
        return {"success": True, "dry_run": False, **self._summary(results)}

    def export_drawing(self, base_file_path: str, extension: str, dry_run: bool = True, confirm: bool = False) -> dict:
        base = str(self.paths.check(base_file_path, "base_file_path"))
        extension = safe_extension(extension)
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "base_file_path": base,
                "extension": extension.upper(),
            }
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="export_drawing")
        if rejection:
            return rejection
        self._ensure_write()
        return {"success": True, "dry_run": False, "data": self.adapter.export_drawing(base, extension)}

    def verify_export_files(
        self,
        file_paths: list[str],
        layout_names: list[str] | None = None,
        min_size_bytes: int = 1024,
        expected_plot_range: dict[str, list[float]] | None = None,
    ) -> dict:
        if not file_paths:
            raise ValidationError("file_paths cannot be empty.")
        self._limit(file_paths, "file_paths")
        checked = [
            str(self.paths.check(item, f"file_paths[{index}]"))
            for index, item in enumerate(file_paths)
        ]
        return {
            "success": True,
            "data": self.adapter.verify_export_files(
                checked,
                layout_names=layout_names,
                min_size_bytes=min_size_bytes,
                expected_plot_range=expected_plot_range,
            ),
        }

    def list_block_definitions(
        self,
        detail: bool = False,
        name_pattern: str | None = None,
        include_anonymous: bool = False,
        limit: int = 200,
    ) -> dict:
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        result = self.adapter.list_block_definitions(detail, name_pattern, include_anonymous, safe_limit)
        blocks = result.pop("blocks")
        return {
            "success": True,
            "count": len(blocks),
            "truncated": result["matching"] > len(blocks),
            **result,
            "data": blocks,
        }

    def _existing_block(self, name: str, label: str) -> dict:
        if not name or not name.strip():
            raise ValidationError(f"{label} is required.")
        info = self.adapter.get_block_definition_info(name.strip())
        if info is None:
            raise ValidationError(f"{label}: block '{name}' does not exist in the active drawing.")
        if info["is_layout"] or info["name"].startswith("*"):
            raise ValidationError(
                f"{label}: '{info['name']}' is a layout or an internal block and cannot be used here."
            )
        if info["is_xref"]:
            raise ValidationError(f"{label}: '{info['name']}' is an external reference.")
        return info

    def rename_block(
        self, old_name: str, new_name: str, dry_run: bool = True, confirm: bool = False
    ) -> dict:
        old = self._existing_block(old_name, "old_name")
        target = check_block_name(new_name, "new_name")
        if target == old["name"]:
            raise ValidationError("new_name is the same as the current name.")
        if target.lower() != old["name"].lower() and self.adapter.get_block_definition_info(target):
            raise ValidationError(
                f"A block named '{target}' already exists. Use replace_block_references to "
                "switch references over to it."
            )
        counted = self.adapter.count_block_references("all_layouts", old["name"], None, False, False)
        plan = {
            "old_name": old["name"],
            "new_name": target,
            "direct_references": sum(counted["counts"].values()),
            "note": (
                "A rename changes the block definition once. Every reference follows, including "
                "references inside other blocks; geometry, positions and counts stay the same."
            ),
        }
        if dry_run:
            return {"success": True, "dry_run": True, "planned": plan}
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="rename_block")
        if rejection:
            return rejection
        self._ensure_write()
        self.adapter.rename_block(old["name"], target)
        renamed = self.adapter.get_block_definition_info(target)
        old_gone = (
            target.lower() == old["name"].lower()
            or self.adapter.get_block_definition_info(old["name"]) is None
        )
        after = self.adapter.count_block_references("all_layouts", target, None, False, False)
        direct_after = sum(after["counts"].values())
        verified = bool(renamed) and renamed["name"] == target and old_gone
        return {
            "success": verified,
            "dry_run": False,
            **plan,
            "direct_references_after": direct_after,
            "verified": verified and direct_after == plan["direct_references"],
        }

    def replace_block_references(
        self,
        old_name: str,
        new_name: str,
        where: str = "direct",
        scope: str = "all_layouts",
        layer: str | None = None,
        handles: list[str] | None = None,
        inside_blocks: list[str] | None = None,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        if where not in {"direct", "nested", "all"}:
            raise ValidationError("where must be 'direct', 'nested' or 'all'.")
        old = self._existing_block(old_name, "old_name")
        new = self._existing_block(new_name, "new_name")
        if old["name"].lower() == new["name"].lower():
            raise ValidationError("old_name and new_name are the same block.")
        if handles:
            if where != "direct":
                raise ValidationError("handles can only be used with where='direct'.")
            self._limit(handles, "handles")
        if inside_blocks:
            if where == "direct":
                raise ValidationError("inside_blocks needs where='nested' or where='all'.")
            self._limit(inside_blocks, "inside_blocks")
            inside_blocks = [
                self._existing_block(name, f"inside_blocks[{index}]")["name"]
                for index, name in enumerate(inside_blocks)
            ]

        plan = self.adapter.plan_block_replacement(
            old["name"], new["name"], where, scope, layer, handles or None, inside_blocks or None
        )
        direct, nested = plan["direct"], plan["nested"]
        summary: dict[str, Any] = {"old_name": old["name"], "new_name": new["name"], "where": where}
        warnings: list[str] = []
        if where in ("direct", "all"):
            summary["direct"] = {
                "count": len(direct["handles"]),
                "by_layer": dict(sorted(direct["by_layer"].items(), key=lambda pair: -pair[1])),
                "with_attributes": direct["with_attributes"],
                "sample_handles": direct["handles"][:20],
                "skipped": direct["skipped"],
            }
            if direct["with_attributes"]:
                warnings.append(
                    f"{direct['with_attributes']} references have attributes; attribute values are "
                    "not carried over to the new block."
                )
        if where in ("nested", "all"):
            instances = nested.get("instances")
            rows = []
            for name, inside in nested["containers"].items():
                row: dict[str, Any] = {"block_name": name, "references_inside": inside}
                if instances is not None:
                    row["placed_instances"] = instances.get(name, 0)
                    row["symbols_affected"] = inside * instances.get(name, 0)
                rows.append(row)
            rows.sort(key=lambda row: (-row.get("symbols_affected", row["references_inside"]), row["block_name"].lower()))
            summary["nested"] = {
                "complete": bool(nested["complete"]),
                "blocks_to_change": len(rows),
                "references_to_change": sum(row["references_inside"] for row in rows),
                "symbols_affected": (
                    sum(row["symbols_affected"] for row in rows) if instances is not None else None
                ),
                "containers": rows[: self.settings.max_query_results],
                "excluded": nested["excluded"],
                "definitions_scanned": nested["definitions_scanned"],
                "definitions_total": nested["definitions_total"],
            }
            summary["nested_complete"] = bool(nested["complete"])
            if not nested["complete"]:
                warnings.append(
                    "The search inside block definitions ran out of time. Run this preview again "
                    "with the same arguments until nested_complete is true."
                )
            elif rows:
                warnings.append(
                    "Changing a reference inside a block changes every placed copy of that block."
                )
        if warnings:
            summary["warnings"] = warnings

        if dry_run:
            return {"success": True, "dry_run": True, **summary}
        if where in ("nested", "all") and not nested["complete"]:
            return {
                "success": False,
                "dry_run": False,
                "message": (
                    "Nothing was changed: the search inside block definitions is not finished. "
                    "Run the preview (dry_run=true) again until nested_complete is true, then execute."
                ),
                **summary,
            }
        self._require_write_enabled()
        rejection = require_permission(
            PermissionLevel.MODIFY, confirm=confirm, operation="replace_block_references"
        )
        if rejection:
            return rejection
        self._ensure_write()
        result = self.adapter.replace_block_references(
            old["name"],
            new["name"],
            direct["handles"] if where in ("direct", "all") else [],
            list(nested["containers"]) if where in ("nested", "all") else [],
        )
        return {
            "success": not result["failed"],
            "dry_run": False,
            **summary,
            "result": {
                "direct_replaced": result["direct_replaced"],
                "nested_replaced": result["nested_replaced"],
                "nested_references_replaced": sum(result["nested_replaced"].values()),
                "failed": result["failed"],
            },
        }

    def count_block_references(
        self,
        scope: str = "all_layouts",
        name_pattern: str | None = None,
        layer: str | None = None,
        by_layer: bool = False,
        include_nested: bool = False,
        limit: int = 100,
        exclude_layers: list[str] | None = None,
    ) -> dict:
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        exclude_layers = [item for item in (exclude_layers or []) if item and item.strip()]
        if exclude_layers or (include_nested and (layer or by_layer)):
            # Layer questions about nested symbols need each symbol's own position
            # in the nesting, not just a multiplication of counts.
            return self._count_block_placements(
                scope, name_pattern, layer, by_layer, include_nested, safe_limit, exclude_layers
            )
        result = self.adapter.count_block_references(scope, name_pattern, layer, by_layer, include_nested)
        counts: dict[str, int] = result["counts"]
        layers: dict[str, dict[str, int]] = result.get("layers", {})
        nested = result.get("nested")
        nested_counts: dict[str, int] = nested["counts"] if nested else {}

        rows = []
        for name in set(counts) | set(nested_counts):
            row: dict[str, Any] = {"block_name": name, "count": counts.get(name, 0)}
            if nested is not None:
                row["nested_count"] = nested_counts.get(name, 0)
                row["total_count"] = row["count"] + row["nested_count"]
            if by_layer:
                row["layers"] = dict(sorted(layers.get(name, {}).items(), key=lambda pair: -pair[1]))
            rows.append(row)
        rows.sort(key=lambda row: (-row.get("total_count", row["count"]), row["block_name"].lower()))

        response: dict[str, Any] = {
            "success": True,
            "complete": bool(result["complete"]),
            "total_references": sum(counts.values()),
            "distinct_blocks": len(rows),
            "truncated": len(rows) > safe_limit,
            "data": rows[:safe_limit],
        }
        if nested is not None:
            response["nested_complete"] = bool(nested["complete"])
            response["total_nested_references"] = sum(nested_counts.values())
            response["definitions_scanned"] = nested.get("definitions_scanned", 0)
            if not nested["complete"]:
                response["note"] = (
                    "Nested counting ran out of time, so nested_count values may be too low. "
                    "Call the tool again with the same arguments within a few minutes: it "
                    "continues from the block definitions already read."
                )
        if not result["complete"]:
            response["note"] = (
                "Counting stopped at the time limit, so counts are too low. "
                "Narrow the request with name_pattern, layer or scope."
            )
        return response

    def _count_block_placements(
        self,
        scope: str,
        name_pattern: str | None,
        layer: str | None,
        by_layer: bool,
        include_nested: bool,
        safe_limit: int,
        exclude_layers: list[str],
    ) -> dict:
        patterns = [name_pattern] if name_pattern and name_pattern.strip() else []
        collected = collect_placements(self.adapter, scope, patterns, layer, exclude_layers)
        rows_by_name: dict[str, dict[str, Any]] = {}
        for placement in collected["placements"]:
            if placement.depth and not include_nested:
                continue
            row = rows_by_name.setdefault(
                placement.block_name,
                {"block_name": placement.block_name, "count": 0, "nested_count": 0, "in_xref_count": 0, "layers": {}},
            )
            row["nested_count" if placement.depth else "count"] += 1
            if placement.in_xref:
                row["in_xref_count"] += 1
            row["layers"][placement.effective_layer] = row["layers"].get(placement.effective_layer, 0) + 1

        rows = []
        for row in rows_by_name.values():
            shaped: dict[str, Any] = {"block_name": row["block_name"], "count": row["count"]}
            if include_nested:
                shaped["nested_count"] = row["nested_count"]
                shaped["total_count"] = row["count"] + row["nested_count"]
            if row["in_xref_count"]:
                shaped["in_xref_count"] = row["in_xref_count"]
            if by_layer:
                shaped["layers"] = dict(sorted(row["layers"].items(), key=lambda pair: (-pair[1], pair[0])))
            rows.append(shaped)
        rows.sort(key=lambda row: (-row.get("total_count", row["count"]), row["block_name"].lower()))

        complete = bool(collected["complete"])
        response: dict[str, Any] = {
            "success": True,
            "complete": complete,
            "total_references": sum(row["count"] for row in rows),
            "distinct_blocks": len(rows),
            "truncated": len(rows) > safe_limit,
            "data": rows[:safe_limit],
            "excluded_references": collected["excluded"],
            "definitions_scanned": collected["definitions_scanned"],
        }
        if include_nested:
            response["nested_complete"] = complete
            response["total_nested_references"] = sum(row["nested_count"] for row in rows)
        if collected["not_expanded"]:
            response["not_expanded"] = collected["not_expanded"][:safe_limit]
        if not complete:
            response["note"] = (
                "The drawing has not been read to the end yet, so no counts are shown. "
                "Call the tool again with the same arguments within a few minutes: it "
                "continues from what was already read."
            )
        return response

    def _list_block_placements(self, scope: str, block_name: str | None, safe_limit: int) -> dict:
        patterns = [block_name] if block_name and block_name.strip() else []
        collected = collect_placements(self.adapter, scope, patterns)
        placements = sorted(collected["placements"], key=lambda item: (item.block_name.lower(), item.depth, item.key))
        data = [
            {
                "handle": placement.handles[-1],
                "block_name": placement.block_name,
                "layer": placement.layer,
                "effective_layer": placement.effective_layer,
                "layout": placement.layout,
                "position": list(placement.position),
                "rotation": placement.rotation,
                "mirrored": placement.mirrored,
                "nested": placement.depth > 0,
                "containers": list(placement.containers),
                "path": placement.key,
                "in_xref": placement.in_xref,
            }
            for placement in placements[:safe_limit]
        ]
        response: dict[str, Any] = {
            "success": True,
            "complete": bool(collected["complete"]),
            "count": len(placements),
            "truncated": len(placements) > safe_limit,
            "data": data,
        }
        if collected["not_expanded"]:
            response["not_expanded"] = collected["not_expanded"][:safe_limit]
        if not collected["complete"]:
            response["note"] = (
                "The drawing has not been read to the end yet, so nothing is listed. "
                "Call the tool again with the same arguments within a few minutes."
            )
        return response

    def list_block_references(
        self,
        scope: str,
        block_name: str | None,
        has_attributes: bool | None,
        limit: int,
        include_nested: bool = False,
    ) -> dict:
        safe_limit = min(max(1, limit), self.settings.max_query_results)
        if include_nested:
            if has_attributes is not None:
                raise ValidationError("has_attributes cannot be combined with include_nested.")
            return self._list_block_placements(scope, block_name, safe_limit)
        refs = self.adapter.list_block_references(
            scope, block_name, has_attributes, safe_limit
        )
        return {
            "success": True,
            "count": len(refs),
            "truncated": len(refs) >= safe_limit,
            "data": refs,
        }

    def get_block_attributes(self, handles: list[str]) -> dict:
        self._limit(handles, "handles")
        return {"success": True, **self._summary(self.adapter.get_block_attributes(handles))}

    def update_block_attributes(
        self, updates: list[BlockAttributePatch], dry_run: bool = True, confirm: bool = False
    ) -> dict:
        self._limit(updates, "updates")
        current = {
            item.get("handle"): item
            for item in self.adapter.get_block_attributes([item.handle for item in updates])
        }
        plan = []
        for update in updates:
            current_item = current.get(update.handle, {})
            attrs = {
                attr["tag"].upper(): attr.get("text", "")
                for attr in current_item.get("attributes", [])
            }
            requested = {tag.upper(): value for tag, value in update.attributes.items()}
            changes = [
                {"tag": tag, "from": attrs.get(tag), "to": value}
                for tag, value in requested.items()
                if attrs.get(tag) != value
            ]
            unmatched = sorted(tag for tag in requested if tag not in attrs)
            plan.append(
                {
                    "handle": update.handle,
                    "block_name": current_item.get("block_name"),
                    "changes": changes,
                    "unmatched_tags": unmatched,
                    "read_error": current_item.get("error"),
                }
            )
        if dry_run:
            return {"success": True, "dry_run": True, "planned": plan}
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="update_block_attributes")
        if rejection:
            return rejection
        self._ensure_write()
        results = self.adapter.update_block_attributes(
            [item.model_dump() for item in updates]
        )
        return {"success": True, "dry_run": False, **self._summary(results)}

    def insert_blocks(self, blocks: list[dict[str, Any]], dry_run: bool = True, confirm: bool = False) -> dict:
        self._limit(blocks, "blocks")
        for index, item in enumerate(blocks):
            for field in ("name", "insertion_point"):
                if field not in item:
                    raise ValidationError(f"blocks[{index}] is missing '{field}'.")
            check_block_name(item["name"], f"blocks[{index}].name")
        if dry_run:
            return {"success": True, "dry_run": True, "planned": blocks}
        self._require_write_enabled()
        rejection = require_permission(PermissionLevel.MODIFY, confirm=confirm, operation="insert_blocks")
        if rejection:
            return rejection
        self._ensure_write()
        results = self.adapter.insert_blocks(blocks)
        return {"success": True, "dry_run": False, **self._summary(results)}
