"""KiCad PCB Editor ActionPlugin entry point for KiCad -> VCarve export."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pcbnew

from .config import (
    ExportSettings,
    Units,
    load_project_settings,
    project_config_path_for_board,
    save_project_settings,
)
from .exporters.dxf_writer import export_geometry_to_dxf
from .exporters.svg_writer import export_geometry_to_svg
from .geometry.coords import extract_board_bbox_nm, nm_to_units
from .geometry.copper_union import (
    ExtractedBoardGeometry,
    extract_board_geometry,
    flatten_copper_contours,
)
from .geometry.dfm_check import run_dfm_check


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
        cfg_file = project_config_path_for_board(board.GetFileName())
        loaded_project_cfg = (
            load_project_settings(cfg_file) if cfg_file is not None else None
        )
        initial = (
            loaded_project_cfg
            or KiCadToVCarvePlugin._session_settings
            or ExportSettings()
        )
        copper_layers = discover_board_copper_layers(board)
        summary = format_board_summary(board)
        if loaded_project_cfg is not None and cfg_file is not None:
            summary += f"\nConfig: Loaded saved settings from {cfg_file.name}"

        with VCarveExportDialog(
            parent=parent,
            initial_settings=initial,
            default_output_path=default_dxf,
            copper_layers=copper_layers,
            board_summary=summary,
            board=board,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            settings = dlg.get_settings()

        # Persist settings per-project (<board>.vcarve.json) and in active session memory
        if cfg_file is not None:
            try:
                save_project_settings(settings, cfg_file)
            except Exception:
                pass
        KiCadToVCarvePlugin._session_settings = replace(settings, output_path=None)

        # Optional Pre-Export CNC Clearance & Slot Width Check (DFM Gate)
        dfm_status_line = ""
        if settings.run_dfm_check_before_export:
            try:
                with wx.BusyCursor():
                    dfm_report = run_dfm_check(board, settings)
            except Exception as exc:
                wx.MessageBox(
                    f"DFM clearance check encountered an error:\n\n{exc}",
                    "KiCad to VCarve — DFM Error",
                    wx.OK | wx.ICON_ERROR,
                    parent=parent,
                )
                return

            if not dfm_report.passed:
                choice = wx.MessageBox(
                    f"{dfm_report.format_summary(units=settings.units)}\n\n"
                    f"Do you want to export the DXF anyway?\n"
                    f"(Click 'No' to cancel and adjust PCB clearances or bit size.)",
                    "KiCad to VCarve — CNC Clearance Warning",
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                    parent=parent,
                )
                if choice != wx.YES:
                    return
                dfm_status_line = (
                    f"DFM Status: Exported with {dfm_report.total_violations} warning(s)\n"
                )
            else:
                min_gap_txt = (
                    f" (min gap {dfm_report.min_copper_gap_mm:.3f} mm)"
                    if dfm_report.min_copper_gap_mm is not None
                    else ""
                )
                dfm_status_line = f"DFM Status: Passed{min_gap_txt}\n"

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
        cfg_line = f"Saved Config: {cfg_file.name}\n" if cfg_file is not None else ""
        alignment_line = (
            f"Alignment Pins: {len(geom.alignment_hole_centers)} "
            f"({settings.alignment_hole_diameter_mm:.3f} mm)\n"
            if geom.alignment_hole_centers
            else ""
        )
        laser_line = (
            f"Laser Layers: {len(geom.laser_copper_regions)} copper region(s), "
            f"{len(geom.laser_board_outlines)} board cut(s), "
            f"{len(geom.laser_internal_cutouts)} internal cut(s), "
            f"{len(geom.laser_drill_holes)} hole(s) "
            f"(kerf {settings.laser_kerf_mm:.3f} mm)\n"
            if settings.generate_laser_layers
            else ""
        )
        laser_warning_line = (
            "Laser Compensation Warnings:\n"
            + "\n".join(f"  - {warning}" for warning in geom.laser_warnings)
            + "\n"
            if geom.laser_warnings
            else ""
        )
        export_title = (
            "KiCad to VCarve — Exported with Warnings"
            if geom.laser_warnings
            else "KiCad to VCarve — Export Complete"
        )
        export_icon = wx.ICON_WARNING if geom.laser_warnings else wx.ICON_INFORMATION
        wx.MessageBox(
            f"Exported VCarve DXF successfully!\n\n"
            f"DXF File: {saved_path}\n"
            f"{svg_line}"
            f"{cfg_line}"
            f"{alignment_line}"
            f"{laser_line}"
            f"{laser_warning_line}"
            f"{dfm_status_line}"
            f"Layer: {settings.copper_layer} (Mirror X: {'Yes' if settings.mirror_x else 'No'})\n"
            f"Board Size: {geom.board_width:.2f} x {geom.board_height:.2f} {unit_label}\n"
            f"CNC Origin: {settings.origin_mode.value}\n"
            f"Pad Mode: {settings.pad_hole_mode.value} | Bit: {settings.tool_description}\n"
            f"Closed Copper Contours: {contour_count}\n"
            f"Through-Hole Drills ({geom.total_drill_holes}): {drill_layers_summary}\n"
            f"Mill Slots / Internal Cutouts: {len(geom.internal_cutouts)} | "
            f"Board Outlines: {len(geom.board_outlines)}",
            export_title,
            wx.OK | export_icon,
            parent=parent,
        )
