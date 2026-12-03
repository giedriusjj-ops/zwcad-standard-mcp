from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Iterable

from zwcad_standard_mcp.models import (
    EntityCreateSpec,
    EntityQuerySpec,
    LayerSpec,
    PlotScopeRequest,
)


class CadAdapter(ABC):
    """Boundary between MCP-facing business logic and a concrete CAD API."""

    @abstractmethod
    def diagnose(self) -> dict: ...

    @abstractmethod
    def get_app_info(self) -> dict: ...

    @abstractmethod
    def get_current_document(self) -> dict: ...

    @abstractmethod
    def list_documents(self) -> list[dict]: ...

    @abstractmethod
    def scan_cad_folder(self, path: str, recursive: bool = False) -> dict: ...

    @abstractmethod
    def open_document(self, path: str, read_only: bool = False) -> dict: ...

    @abstractmethod
    def close_document(self, name: str, save_changes: bool = False) -> dict: ...

    @abstractmethod
    def activate_document(self, name: str) -> dict: ...

    @abstractmethod
    def save_document(self, file_path: str | None = None) -> dict: ...

    @abstractmethod
    def list_layers(self, detail: bool = True) -> list[dict]: ...

    @abstractmethod
    def ensure_layers(self, layers: list[LayerSpec]) -> list[dict]: ...

    @abstractmethod
    def audit_drawing(self, sample_limit: int) -> dict: ...

    @abstractmethod
    def get_selected_entities(self, limit: int) -> list[dict]: ...

    @abstractmethod
    def query_entities(self, query: EntityQuerySpec) -> list[dict]: ...

    @abstractmethod
    def get_entity_details(self, handles: list[str]) -> list[dict]: ...

    @abstractmethod
    def update_entity_properties(self, handles: list[str], properties: dict[str, Any]) -> list[dict]: ...

    @abstractmethod
    def transform_entities(self, action: str, handles: list[str], params: dict[str, Any]) -> list[dict]: ...

    @abstractmethod
    def delete_entities(self, handles: list[str]) -> list[dict]: ...

    @abstractmethod
    def create_entities(self, entities: list[EntityCreateSpec]) -> list[dict]: ...

    @abstractmethod
    def list_layouts(self) -> list[dict]: ...

    @abstractmethod
    def get_layout_plot_settings(self, layout_name: str | None) -> dict: ...

    @abstractmethod
    def get_plot_capabilities(self) -> dict: ...

    @abstractmethod
    def preview_plot_scope(self, request: PlotScopeRequest) -> dict: ...

    @abstractmethod
    def get_current_view(self) -> dict: ...

    @abstractmethod
    def get_drawing_extents(self) -> dict: ...

    @abstractmethod
    def activate_layout(self, name: str) -> dict: ...

    @abstractmethod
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
    ) -> list[dict]: ...

    @abstractmethod
    def export_drawing(self, base_file_path: str, extension: str) -> dict: ...

    @abstractmethod
    def verify_export_files(
        self,
        file_paths: list[str],
        layout_names: list[str] | None = None,
        min_size_bytes: int = 1024,
        expected_plot_range: dict[str, list[float]] | None = None,
    ) -> dict: ...

    @abstractmethod
    def list_block_definitions(
        self,
        detail: bool,
        name_pattern: str | None = None,
        include_anonymous: bool = False,
        limit: int = 200,
    ) -> dict: ...

    @abstractmethod
    def get_block_definition_info(self, name: str) -> dict | None: ...

    @abstractmethod
    def rename_block(self, old_name: str, new_name: str) -> dict: ...

    @abstractmethod
    def plan_block_replacement(
        self,
        old_name: str,
        new_name: str,
        where: str,
        scope: str,
        layer: str | None,
        handles: list[str] | None,
        inside_blocks: list[str] | None,
    ) -> dict: ...

    @abstractmethod
    def replace_block_references(
        self,
        old_name: str,
        new_name: str,
        handles: list[str],
        containers: list[str],
    ) -> dict: ...

    @abstractmethod
    def count_block_references(
        self,
        scope: str,
        name_pattern: str | None,
        layer: str | None,
        by_layer: bool,
        include_nested: bool,
    ) -> dict: ...

    def release_readings(self) -> None:
        """Forget everything read from drawings so far.

        Called after every finished answer and after every error. An adapter
        that keeps what it read (to continue an unfinished read on the next
        call) drops it here, so the next question reads the drawing as it is
        then, including edits made by hand that add or remove no object.
        """

    @abstractmethod
    def block_placement_sources(
        self, scope: str, name_patterns: list[str], with_attributes: bool = False, document: str | None = None
    ) -> dict:
        """Raw data for ``placements.expand_placements``.

        Returns ``{"top": list[Reference], "definitions": dict[str, Definition],
        "complete": bool, "definitions_scanned": int}``. Only what the patterns
        need is included: top-level references whose block matches or contains
        a match, and inside each such container the references that match or
        contain a match. ``definitions`` holds every such block that is
        defined, also one that holds no other block, because its base point
        decides where its contents are shown. No patterns means every block.
        ``complete`` is false when a time limit stopped the read; calling
        again continues it.

        ``document`` names another open drawing (its full path, or its name
        when only one open drawing has it) to read instead of the active
        one. That drawing is not changed, and the drawing that was active
        is active again when the call returns.
        """

    @abstractmethod
    def set_reference_layers(self, changes: list[dict[str, Any]], layer: str, create_layer: bool = False) -> list[dict]:
        """Move block references to ``layer``, in one undo step.

        Each change is ``{"handle", "block_name", "container"}``; ``container``
        is the block definition that holds the reference, or None for a
        reference placed directly in the drawing. A reference is changed only
        when it is a block reference of that block. Returns one result per
        change: ``{"handle", "container", "success", "old_layer", "new_layer"}``
        or ``{"handle", "container", "success": False, "error"}``. A missing
        layer is created only with ``create_layer``.
        """

    @abstractmethod
    def list_outlines(self, layer: str) -> dict:
        """Closed polylines placed directly in model space on one layer.

        Returns ``{"outlines": list[areas.Outline], "open": list[str],
        "not_supported": dict[str, int]}``: the outlines, the handles of open
        polylines on that layer, and how many other objects on the layer could
        have been meant as outlines but are not read (old-style polylines,
        circles, polylines not drawn flat).
        """

    @abstractmethod
    def list_text_objects(
        self, where: str, layer: str | None, inside_blocks: list[str] | None, scope: str
    ) -> dict:
        """Texts, multiline texts, leader texts and attribute values.

        ``where`` is ``direct`` (placed in the layouts of ``scope``), ``nested``
        (inside the definitions of blocks used in ``scope``; ``inside_blocks``
        limits them by name pattern) or ``all``. ``layer`` keeps objects whose
        own layer has that name. Returns ``{"objects": [{"handle", "kind",
        "raw", "layer", "container", "tag", "position", "in_xref", "layout",
        "owner"}], "instances": {container: placed copies}, "complete":
        bool}``. ``kind`` is text, mtext, mleader or attribute; ``container``
        is None for direct objects; ``position`` is in the container's own
        coordinates and may be None; ``layout`` is the layout a direct object
        is on (None inside a block); ``owner`` is the handle of the block
        reference an attribute belongs to (None for other kinds). When
        ``complete`` is false, call again to continue.
        """

    @abstractmethod
    def set_text_values(self, changes: list[dict[str, Any]]) -> list[dict]:
        """Write new text into objects, in one undo step.

        Each change is ``{"handle", "old", "new"}`` with raw strings; an object
        whose text is no longer ``old`` is left alone. Returns one
        ``{"handle", "success"}`` (with ``error`` on failure) per change.
        """

    @abstractmethod
    def block_extents(self, names: list[str]) -> dict[str, Any]:
        """Bounding box of each block definition in its own coordinates:
        ``{name: ((min_x, min_y), (max_x, max_y)) or None}``."""

    @abstractmethod
    def measure_direct_lengths(self, layer_pattern: str | None) -> dict:
        """Lengths of lines, polylines and arcs placed directly in model space.

        Returns ``{"layers": {layer: {"objects": int, "length": float}},
        "curves": {layer: int}, "complete": bool}``; ``curves`` counts splines
        and ellipses, which are not measured.
        """

    @abstractmethod
    def definition_lengths(self, scope: str) -> dict:
        """The same per block definition, for every block used in that scope:
        ``{"definitions": {block: {"layers": {...}, "curves": {...}}}, "complete": bool}``."""

    @abstractmethod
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
        """Draw a table in model space, in one undo step; its top left corner is ``insertion``.

        ``rows[0]`` holds the title alone; every other row has one plain text
        per column. The layer is created when missing. ``symbols`` names, per
        row, a block to place as a sample in the first column (or None).
        Returns ``{"handle", "symbol_handles", "symbols_failed", "width",
        "height"}``; nothing is left behind when the table cannot be drawn.
        """

    @abstractmethod
    def drawing_units(self) -> int:
        """The drawing's insertion unit (INSUNITS): 4 millimetres, 5 centimetres, 6 metres, 0 none."""

    @abstractmethod
    def list_block_references(
        self,
        scope: str,
        block_name: str | None,
        has_attributes: bool | None,
        limit: int,
    ) -> list[dict]: ...

    @abstractmethod
    def get_block_attributes(self, handles: list[str]) -> list[dict]: ...

    @abstractmethod
    def update_block_attributes(self, updates: list[dict[str, Any]]) -> list[dict]: ...

    @abstractmethod
    def insert_blocks(self, blocks: list[dict[str, Any]]) -> list[dict]: ...

    @abstractmethod
    def begin_undo(self) -> None: ...

    @abstractmethod
    def end_undo(self) -> None: ...
