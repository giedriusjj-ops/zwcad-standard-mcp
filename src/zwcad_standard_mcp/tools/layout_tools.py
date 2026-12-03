from __future__ import annotations

from typing import Any

from zwcad_standard_mcp.models import PlotScopeRequest
from zwcad_standard_mcp.services import CadService

from .common import invoke


def register_layout_tools(mcp: Any, service: CadService) -> None:
    @mcp.tool()
    def list_layouts() -> dict:
        """List model space and all layouts, and return the active layout and a summary of the plot configuration."""
        return invoke(service.list_layouts)

    @mcp.tool()
    def activate_layout(name: str) -> dict:
        """Switch to the given model or paper layout."""
        return invoke(service.activate_layout, name)

    @mcp.tool()
    def get_layout_plot_settings(layout_name: str | None = None) -> dict:
        """Read a layout's plot settings: paper size, plot area, window coordinates, device, scale, orientation, plot style and so on; reads the active layout when layout_name is omitted."""
        return invoke(service.get_layout_plot_settings, layout_name)

    @mcp.tool()
    def get_plot_capabilities() -> dict:
        """Read the plot devices, paper sizes and output formats supported by the current ZWCAD environment, for planning plots."""
        return invoke(service.get_plot_capabilities)

    @mcp.tool()
    def preview_plot_scope(request: PlotScopeRequest) -> dict:
        """Resolve and preview the final plot area; returns the bounding box, the clipping risk and the related plot settings."""
        return invoke(service.preview_plot_scope, request)

    @mcp.tool()
    def get_current_view() -> dict:
        """Read the center, size (width and height) and bounding box of the current CAD view; use it when plotting the current display (scope_type='display')."""
        return invoke(service.get_current_view)

    @mcp.tool()
    def get_drawing_extents() -> dict:
        """Read the drawing's actual extents (the smallest rectangle enclosing all entities); use it when plotting the drawing extents (scope_type='extents')."""
        return invoke(service.get_drawing_extents)

    @mcp.tool()
    def plot_layouts(
        layout_names: list[str],
        output_dir: str,
        plot_configuration: str | None = None,
        extension: str = "pdf",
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
        """Plot layouts to files in bulk. Supports choosing the plot area (display/extents/limits/view/window/layout), window coordinates, centering, fit to paper and a custom scale; dry_run=true only previews, and files are produced only with dry_run=false and confirm=true."""
        return invoke(
            service.plot_layouts,
            layout_names,
            output_dir,
            plot_configuration,
            extension,
            scope_type,
            window_lower_left,
            window_upper_right,
            selected_handles,
            center_plot,
            fit_to_paper,
            custom_scale,
            override_policy,
            dry_run,
            confirm,
        )

    @mcp.tool()
    def export_drawing(
        base_file_path: str,
        extension: str = "DXF",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict:
        """Export all objects of the current drawing with ZWCAD Export; dry_run=true only previews, and the export runs only with dry_run=false and confirm=true."""
        return invoke(service.export_drawing, base_file_path, extension, dry_run, confirm)

    @mcp.tool()
    def verify_export_files(
        file_paths: list[str],
        layout_names: list[str] | None = None,
        min_size_bytes: int = 1024,
        expected_plot_range: dict[str, list[float]] | None = None,
    ) -> dict:
        """Verify exported files: that they exist, meet the minimum size and have a recognized signature for common formats. The layout and plot-range checks are plausibility checks only: a layout name must appear in the file name, and expected_plot_range must have a non-zero area. The plotted area inside the file is not inspected."""
        return invoke(service.verify_export_files, file_paths, layout_names, min_size_bytes, expected_plot_range)
