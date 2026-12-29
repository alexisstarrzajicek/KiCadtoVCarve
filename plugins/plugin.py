"""KiCad PCB Editor ActionPlugin entry point for KiCad -> VCarve export."""

from __future__ import annotations

from pathlib import Path

import pcbnew

from .config import ExportSettings, Units
from .exporters.dxf_writer import export_geometry_to_dxf
from .exporters.svg_writer import export_geometry_to_svg
from .geometry.coords import extract_board_bbox_nm, nm_to_units
from .geometry.copper_union import (
    ExtractedBoardGeometry,
    extract_board_geometry,
    flatten_copper_contours,
)


def default_output_dxf_path(board: pcbnew.BOARD) -> Path:
    """Determine default <project>/<board_stem>_vcarve.dxf path from a KiCad BOARD."""
    board_filename = str(board.GetFileName() or "").strip()
    if board_filename:
        board_path = Path(board_filename)
        return board_path.with_name(f"{board_path.stem}_vcarve.dxf")
    return Path.home() / "pcb_vcarve.dxf"


def run_headless_export(
    board: pcbnew.BOARD,
    settings: ExportSettings | None = None,
) -> tuple[Path, ExtractedBoardGeometry]:
    """Execute the full geometry extraction and DXF (plus optional SVG) export pipeline."""
    cfg = settings or ExportSettings()
    out_path = cfg.output_path or default_output_dxf_path(board)

    geometry = extract_board_geometry(board, cfg)
    saved_path = export_geometry_to_dxf(geometry, out_path, units=cfg.units)
    if cfg.export_svg_preview:
        export_geometry_to_svg(
            geometry, saved_path.with_suffix(".svg"), units=cfg.units
        )
    return saved_path, geometry


def format_board_summary(board: pcbnew.BOARD) -> str:
    """Build a concise human-readable summary of the active PCB for the export dialog."""
    raw_name = str(board.GetFileName() or "").strip()
    board_label = Path(raw_name).name if raw_name else "(Unsaved Board)"
    track_count = len(board.GetTracks())
    fp_count = len(board.GetFootprints())

    try:
        bbox = extract_board_bbox_nm(board)
        w_mm = nm_to_units(bbox.width_nm, Units.MM)
        h_mm = nm_to_units(bbox.height_nm, Units.MM)
        size_str = f"{w_mm:.2f} x {h_mm:.2f} mm"
    except ValueError:
        size_str = "No board outline/geometry detected yet"

    return (
        f"Board: {board_label}   |   Size: {size_str}\n"
        f"Footprints: {fp_count}   |   Track/Via Segments: {track_count}"
    )


class KiCadToVCarvePlugin(pcbnew.ActionPlugin):
    """Toolbar / Tools -> External Plugins action inside KiCad PCB Editor."""

    _session_settings: ExportSettings | None = None

    def defaults(self) -> None:
        self.name = "Export to Vectric VCarve (DXF)"
        self.category = "Fabrication / CAM"
        self.description = (
            "Export boolean-unioned copper trace outlines, slots, and board cutout "
            "to a layered DXF ready for Vectric VCarve."
        )
        self.show_toolbar_button = True
        icon_path = Path(__file__).resolve().parent / "resources" / "icon.png"
        if icon_path.is_file():
            self.icon_file_name = str(icon_path)

    def Run(self) -> None:
        import wx

        from .ui_dialog import (
            VCarveExportDialog,
            discover_board_copper_layers,
            find_pcbnew_parent_window,
        )

        parent = find_pcbnew_parent_window()
        board = pcbnew.GetBoard()
        if board is None:
            wx.MessageBox(
                "No active PCB board is loaded in KiCad.",
                "KiCad to VCarve",
                wx.OK | wx.ICON_WARNING,
                parent=parent,
            )
            return

        default_dxf = default_output_dxf_path(board)
        initial = KiCadToVCarvePlugin._session_settings or ExportSettings()
        copper_layers = discover_board_copper_layers(board)
        summary = format_board_summary(board)

        with VCarveExportDialog(
            parent=parent,
            initial_settings=initial,
            default_output_path=default_dxf,
            copper_layers=copper_layers,
            board_summary=summary,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            settings = dlg.get_settings()

        # Persist settings for repeat exports in this KiCad session (clear board-specific path)
        KiCadToVCarvePlugin._session_settings = ExportSettings(
            copper_layer=settings.copper_layer,
            mirror_x=settings.mirror_x,
            origin_mode=settings.origin_mode,
            units=settings.units,
            pad_hole_mode=settings.pad_hole_mode,
            pilot_hole_diameter_mm=settings.pilot_hole_diameter_mm,
            tool_diameter_mm=settings.tool_diameter_mm,
            arc_tolerance_mm=settings.arc_tolerance_mm,
            export_drills=settings.export_drills,
            include_via_drills=settings.include_via_drills,
            drill_merge_tolerance_mm=settings.drill_merge_tolerance_mm,
            include_pocket_boundary=settings.include_pocket_boundary,
            pocket_boundary_offset_mm=settings.pocket_boundary_offset_mm,
            export_svg_preview=settings.export_svg_preview,
            fallback_aux_to_bbox=settings.fallback_aux_to_bbox,
            output_path=None,
        )

        try:
            with wx.BusyCursor():
                saved_path, geom = run_headless_export(board, settings)
        except Exception as exc:
            wx.MessageBox(
                f"VCarve DXF export failed:\n\n{exc}",
                "KiCad to VCarve — Error",
                wx.OK | wx.ICON_ERROR,
                parent=parent,
            )
            return

        contour_count = len(flatten_copper_contours(geom.copper_regions))
        unit_label = settings.units.value
        drill_layers_summary = (
            ", ".join(f"{g.layer_name} ({len(g.centers)})" for g in geom.drill_groups)
            if geom.drill_groups
            else "None"
        )
        svg_line = (
            f"SVG Preview: {saved_path.with_suffix('.svg')}\n"
            if settings.export_svg_preview
            else ""
        )
        wx.MessageBox(
            f"Exported VCarve DXF successfully!\n\n"
            f"DXF File: {saved_path}\n"
            f"{svg_line}"
            f"Layer: {settings.copper_layer} (Mirror X: {'Yes' if settings.mirror_x else 'No'})\n"
            f"Board Size: {geom.board_width:.2f} x {geom.board_height:.2f} {unit_label}\n"
            f"CNC Origin: {settings.origin_mode.value}\n"
            f"Pad Mode: {settings.pad_hole_mode.value} | Bit: {settings.tool_diameter_mm:.2f} mm\n"
            f"Closed Copper Contours: {contour_count}\n"
            f"Through-Hole Drills ({geom.total_drill_holes}): {drill_layers_summary}\n"
            f"Mill Slots / Internal Cutouts: {len(geom.internal_cutouts)} | "
            f"Board Outlines: {len(geom.board_outlines)}",
            "KiCad to VCarve — Export Complete",
            wx.OK | wx.ICON_INFORMATION,
            parent=parent,
        )
