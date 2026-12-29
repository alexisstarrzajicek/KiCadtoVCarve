"""wxPython Export Settings Dialog for KiCad -> Vectric VCarve DXF Exporter."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import wx

from .config import ExportSettings, OriginMode, PadHoleMode, Units

_ORIGIN_CHOICES: list[tuple[OriginMode, str]] = [
    (OriginMode.BBOX_BOTTOM_LEFT, "Bottom-Left of Board Outline (0, 0) [Default]"),
    (OriginMode.BBOX_CENTER, "Center of Board Outline (0, 0)"),
    (OriginMode.KICAD_AUX_ORIGIN, "KiCad Drill / Place (Aux) Origin"),
]

_PAD_MODE_CHOICES: list[tuple[PadHoleMode, str]] = [
    (PadHoleMode.SOLID, "Solid Pads (Recommended — drill layers cut holes)"),
    (PadHoleMode.PILOT, "Etched Pilot Holes (small center spot-drill rings)"),
    (PadHoleMode.EXACT, "Exact Pad Hole Cutouts on Copper Layer"),
]

_UNIT_CHOICES: list[tuple[Units, str]] = [
    (Units.MM, "Millimeters (mm)"),
    (Units.INCH, "Inches (in)"),
]


def discover_board_copper_layers(board: object | None) -> list[str]:
    """Return enabled copper layer names from a pcbnew.BOARD, putting B.Cu and F.Cu first."""
    default_layers = ["B.Cu", "F.Cu"]
    if board is None:
        return default_layers

    try:
        import pcbnew

        enabled = board.GetEnabledLayers()  # type: ignore[attr-defined]
        cu_stack = list(enabled.CuStack())
        names = [str(board.GetLayerName(lid)) for lid in cu_stack]  # type: ignore[attr-defined]
    except Exception:
        return default_layers

    ordered: list[str] = []
    for preferred in ("B.Cu", "F.Cu"):
        if preferred in names:
            ordered.append(preferred)
    for name in names:
        if name not in ordered:
            ordered.append(name)
    return ordered or default_layers


def find_pcbnew_parent_window() -> wx.Window | None:
    """Locate KiCad's active PCB Editor top-level frame to parent modal dialogs cleanly."""
    for win in wx.GetTopLevelWindows():
        title = win.GetTitle().lower()
        if "pcb editor" in title or "pcbnew" in title:
            return win
    return wx.GetActiveWindow()


class VCarveExportDialog(wx.Dialog):
    """Modal configuration dialog for exporting KiCad boards to Vectric VCarve DXF."""

    def __init__(
        self,
        parent: wx.Window | None,
        initial_settings: ExportSettings,
        default_output_path: Path,
        copper_layers: Sequence[str] | None = None,
        board_summary: str = "",
        board: object | None = None,
    ) -> None:
        super().__init__(
            parent,
            title="Export PCB to Vectric VCarve (DXF)",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )

        self._initial = initial_settings
        self._board = board
        self._layers = list(copper_layers) if copper_layers else ["B.Cu", "F.Cu"]
        if initial_settings.copper_layer not in self._layers:
            self._layers.insert(0, initial_settings.copper_layer)

        self._mirror_manually_overridden = False
        self._validated_settings: ExportSettings | None = None

        self._build_ui(default_output_path, board_summary)
        self._populate_initial_values(initial_settings, default_output_path)
        self.Fit()
        self.SetMinSize(self.GetSize())
        if parent is not None:
            self.CenterOnParent()
        else:
            self.CenterOnScreen()

    def _build_ui(self, default_output_path: Path, board_summary: str) -> None:
        outer_sizer = wx.BoxSizer(wx.VERTICAL)

        # Optional Board Info Banner
        if board_summary:
            info_box = wx.StaticBoxSizer(wx.VERTICAL, self, "Active PCB Summary")
            lbl_info = wx.StaticText(info_box.GetStaticBox(), label=board_summary)
            info_box.Add(lbl_info, 0, wx.ALL | wx.EXPAND, 6)
            outer_sizer.Add(info_box, 0, wx.ALL | wx.EXPAND, 8)

        # 1. Copper & Coordinate Setup Group
        copper_box = wx.StaticBoxSizer(wx.VERTICAL, self, "Copper Layer && CNC Work Origin")
        cb_parent = copper_box.GetStaticBox()
        grid_cu = wx.FlexGridSizer(cols=2, vgap=8, hgap=12)
        grid_cu.AddGrowableCol(1, 1)

        grid_cu.Add(
            wx.StaticText(cb_parent, label="Copper Layer:"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.choice_layer = wx.Choice(cb_parent, choices=self._layers)
        grid_cu.Add(self.choice_layer, 1, wx.EXPAND)

        grid_cu.AddSpacer(0)
        self.chk_mirror_x = wx.CheckBox(
            cb_parent,
            label="Mirror Horizontally (recommended for B.Cu bottom-side milling)",
        )
        grid_cu.Add(self.chk_mirror_x, 1, wx.EXPAND)

        grid_cu.Add(
            wx.StaticText(cb_parent, label="CNC X/Y Origin:"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.choice_origin = wx.Choice(
            cb_parent, choices=[label for _, label in _ORIGIN_CHOICES]
        )
        grid_cu.Add(self.choice_origin, 1, wx.EXPAND)

        grid_cu.Add(
            wx.StaticText(cb_parent, label="Pad Copper Mode:"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.choice_pad_mode = wx.Choice(
            cb_parent, choices=[label for _, label in _PAD_MODE_CHOICES]
        )
        grid_cu.Add(self.choice_pad_mode, 1, wx.EXPAND)

        self.lbl_pilot_dia = wx.StaticText(cb_parent, label="Pilot Hole Diameter (mm):")
        grid_cu.Add(self.lbl_pilot_dia, 0, wx.ALIGN_CENTER_VERTICAL)
        self.txt_pilot_dia = wx.TextCtrl(cb_parent)
        grid_cu.Add(self.txt_pilot_dia, 1, wx.EXPAND)

        copper_box.Add(grid_cu, 1, wx.ALL | wx.EXPAND, 8)
        outer_sizer.Add(copper_box, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)

        # 2. CNC Tool & Export Precision Group
        tool_box = wx.StaticBoxSizer(wx.VERTICAL, self, "CNC Tooling && DXF Precision")
        tb_parent = tool_box.GetStaticBox()
        grid_tool = wx.FlexGridSizer(cols=2, vgap=8, hgap=12)
        grid_tool.AddGrowableCol(1, 1)

        grid_tool.Add(
            wx.StaticText(tb_parent, label="Default Milling Bit (mm):"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.txt_tool_dia = wx.TextCtrl(tb_parent)
        self.txt_tool_dia.SetToolTip(
            "Target isolation/routing bit diameter in mm (default 0.80 mm)."
        )
        grid_tool.Add(self.txt_tool_dia, 1, wx.EXPAND)

        grid_tool.Add(
            wx.StaticText(tb_parent, label="Output DXF Units:"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.choice_units = wx.Choice(
            tb_parent, choices=[label for _, label in _UNIT_CHOICES]
        )
        grid_tool.Add(self.choice_units, 1, wx.EXPAND)

        grid_tool.Add(
            wx.StaticText(tb_parent, label="Arc Tolerance (mm):"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.txt_arc_tol = wx.TextCtrl(tb_parent)
        self.txt_arc_tol.SetToolTip(
            "Maximum chord deviation in mm when converting curved tracks/pads (default 0.01 mm)."
        )
        grid_tool.Add(self.txt_arc_tol, 1, wx.EXPAND)

        tool_box.Add(grid_tool, 1, wx.ALL | wx.EXPAND, 8)

        self.chk_run_dfm = wx.CheckBox(
            tb_parent,
            label="Run CNC clearance && slot-width check (DFM) before exporting",
        )
        tool_box.Add(
            self.chk_run_dfm, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8
        )
        outer_sizer.Add(tool_box, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)

        # 3. Through-Hole Drilling & Copper Rubout Layers Group (Phase 2)
        drill_box = wx.StaticBoxSizer(
            wx.VERTICAL, self, "Drilling && Optional VCarve Layers"
        )
        db_parent = drill_box.GetStaticBox()

        self.chk_export_drills = wx.CheckBox(
            db_parent,
            label="Export Through-Hole Drills (grouped onto DRILL_<size> layers; oval drills -> MILL_SLOTS)",
        )
        drill_box.Add(self.chk_export_drills, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 8)

        self.chk_via_drills = wx.CheckBox(
            db_parent,
            label="Include Via Drill Holes (for wire links / jumper vias)",
        )
        drill_box.Add(self.chk_via_drills, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.EXPAND, 6)

        grid_drill = wx.FlexGridSizer(cols=2, vgap=8, hgap=12)
        grid_drill.AddGrowableCol(1, 1)

        self.lbl_drill_tol = wx.StaticText(
            db_parent, label="Drill Snap / Merge Tolerance (mm):"
        )
        grid_drill.Add(self.lbl_drill_tol, 0, wx.ALIGN_CENTER_VERTICAL)
        self.txt_drill_tol = wx.TextCtrl(db_parent)
        self.txt_drill_tol.SetToolTip(
            "0.00 keeps exact drill sizes. Setting e.g. 0.05 merges nearby hole sizes "
            "(snapping to the larger diameter so component leads fit) to reduce bit swaps."
        )
        grid_drill.Add(self.txt_drill_tol, 1, wx.EXPAND)

        self.chk_pocket_boundary = wx.CheckBox(
            db_parent,
            label="Generate COPPER_POCKET_BOUNDARY layer",
        )
        grid_drill.Add(self.chk_pocket_boundary, 0, wx.ALIGN_CENTER_VERTICAL)

        pocket_row = wx.BoxSizer(wx.HORIZONTAL)
        self.lbl_pocket_offset = wx.StaticText(db_parent, label="Offset (mm):")
        self.txt_pocket_offset = wx.TextCtrl(db_parent)
        self.txt_pocket_offset.SetToolTip(
            "Offset from BOARD_OUTLINE in mm (negative = inset inside board edge, positive = outset)."
        )
        pocket_row.Add(self.lbl_pocket_offset, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 6)
        pocket_row.Add(self.txt_pocket_offset, 1, wx.EXPAND)
        grid_drill.Add(pocket_row, 1, wx.EXPAND)

        drill_box.Add(grid_drill, 1, wx.ALL | wx.EXPAND, 8)
        outer_sizer.Add(drill_box, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)

        # 4. Output File Group
        out_box = wx.StaticBoxSizer(wx.VERTICAL, self, "Output VCarve DXF && Preview")
        ob_parent = out_box.GetStaticBox()
        path_row = wx.BoxSizer(wx.HORIZONTAL)

        self.txt_output_path = wx.TextCtrl(
            ob_parent, value=str(default_output_path), size=wx.Size(380, -1)
        )
        self.btn_browse = wx.Button(ob_parent, label="Browse...")
        path_row.Add(self.txt_output_path, 1, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 6)
        path_row.Add(self.btn_browse, 0, wx.ALIGN_CENTER_VERTICAL)

        out_box.Add(path_row, 0, wx.ALL | wx.EXPAND, 8)

        self.chk_svg_preview = wx.CheckBox(
            ob_parent,
            label="Also export layered SVG visual preview (<output>_vcarve.svg)",
        )
        out_box.Add(self.chk_svg_preview, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
        outer_sizer.Add(out_box, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)

        # 5. Dialog Action Buttons
        action_row = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_dfm_check = wx.Button(self, label="Check Clearances (DFM)")
        self.btn_dfm_check.SetToolTip(
            "Analyze net-to-net copper clearances and internal slot widths against the selected milling bit."
        )
        self.btn_dfm_check.Enable(self._board is not None)
        action_row.Add(self.btn_dfm_check, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 12)
        action_row.AddStretchSpacer(1)

        btn_sizer = wx.StdDialogButtonSizer()
        self.btn_export = wx.Button(self, wx.ID_OK, label="Export DXF")
        self.btn_export.SetDefault()
        self.btn_cancel = wx.Button(self, wx.ID_CANCEL, label="Cancel")
        btn_sizer.AddButton(self.btn_export)
        btn_sizer.AddButton(self.btn_cancel)
        btn_sizer.Realize()
        action_row.Add(btn_sizer, 0, wx.ALIGN_CENTER_VERTICAL)

        outer_sizer.Add(action_row, 0, wx.ALL | wx.EXPAND, 10)

        self.SetSizer(outer_sizer)

        # Bind events
        self.choice_layer.Bind(wx.EVT_CHOICE, self._on_layer_changed)
        self.chk_mirror_x.Bind(wx.EVT_CHECKBOX, self._on_mirror_toggled)
        self.choice_pad_mode.Bind(wx.EVT_CHOICE, self._on_pad_mode_changed)
        self.chk_export_drills.Bind(wx.EVT_CHECKBOX, self._on_drill_toggle)
        self.chk_pocket_boundary.Bind(wx.EVT_CHECKBOX, self._on_pocket_toggle)
        self.btn_browse.Bind(wx.EVT_BUTTON, self._on_browse)
        self.btn_dfm_check.Bind(wx.EVT_BUTTON, self._on_dfm_check_clicked)
        self.btn_export.Bind(wx.EVT_BUTTON, self._on_export_clicked)

    def _populate_initial_values(
        self, settings: ExportSettings, default_output_path: Path
    ) -> None:
        layer_idx = self._layers.index(settings.copper_layer)
        self.choice_layer.SetSelection(layer_idx)
        self.chk_mirror_x.SetValue(settings.mirror_x)

        origin_modes = [m for m, _ in _ORIGIN_CHOICES]
        self.choice_origin.SetSelection(
            origin_modes.index(settings.origin_mode)
            if settings.origin_mode in origin_modes
            else 0
        )

        pad_modes = [m for m, _ in _PAD_MODE_CHOICES]
        self.choice_pad_mode.SetSelection(
            pad_modes.index(settings.pad_hole_mode)
            if settings.pad_hole_mode in pad_modes
            else 0
        )

        unit_modes = [u for u, _ in _UNIT_CHOICES]
        self.choice_units.SetSelection(
            unit_modes.index(settings.units) if settings.units in unit_modes else 0
        )

        self.txt_pilot_dia.SetValue(f"{settings.pilot_hole_diameter_mm:.2f}")
        self.txt_tool_dia.SetValue(f"{settings.tool_diameter_mm:.2f}")
        self.txt_arc_tol.SetValue(f"{settings.arc_tolerance_mm:.3f}")
        self.chk_run_dfm.SetValue(settings.run_dfm_check_before_export)

        self.chk_export_drills.SetValue(settings.export_drills)
        self.chk_via_drills.SetValue(settings.include_via_drills)
        self.txt_drill_tol.SetValue(f"{settings.drill_merge_tolerance_mm:.2f}")
        self.chk_pocket_boundary.SetValue(settings.include_pocket_boundary)
        self.txt_pocket_offset.SetValue(f"{settings.pocket_boundary_offset_mm:.2f}")
        self.chk_svg_preview.SetValue(settings.export_svg_preview)

        target_path = settings.output_path or default_output_path
        self.txt_output_path.SetValue(str(target_path))
        self._sync_pilot_field_enabled()
        self._sync_drill_fields_enabled()
        self._sync_pocket_fields_enabled()

    def _sync_pilot_field_enabled(self) -> None:
        sel = self.choice_pad_mode.GetSelection()
        is_pilot = (
            0 <= sel < len(_PAD_MODE_CHOICES)
            and _PAD_MODE_CHOICES[sel][0] is PadHoleMode.PILOT
        )
        self.lbl_pilot_dia.Enable(is_pilot)
        self.txt_pilot_dia.Enable(is_pilot)

    def _sync_drill_fields_enabled(self) -> None:
        enabled = bool(self.chk_export_drills.GetValue())
        self.chk_via_drills.Enable(enabled)
        self.lbl_drill_tol.Enable(enabled)
        self.txt_drill_tol.Enable(enabled)

    def _sync_pocket_fields_enabled(self) -> None:
        enabled = bool(self.chk_pocket_boundary.GetValue())
        self.lbl_pocket_offset.Enable(enabled)
        self.txt_pocket_offset.Enable(enabled)

    def _on_layer_changed(self, _event: wx.CommandEvent) -> None:
        """Auto-set Mirror X to True for B.Cu and False for F.Cu unless manually overridden."""
        if not self._mirror_manually_overridden:
            selected_layer = self._layers[self.choice_layer.GetSelection()]
            self.chk_mirror_x.SetValue(selected_layer == "B.Cu")

    def _on_mirror_toggled(self, _event: wx.CommandEvent) -> None:
        self._mirror_manually_overridden = True

    def _on_pad_mode_changed(self, _event: wx.CommandEvent) -> None:
        self._sync_pilot_field_enabled()

    def _on_drill_toggle(self, _event: wx.CommandEvent) -> None:
        self._sync_drill_fields_enabled()

    def _on_pocket_toggle(self, _event: wx.CommandEvent) -> None:
        self._sync_pocket_fields_enabled()

    def _on_browse(self, _event: wx.CommandEvent) -> None:
        current = Path(self.txt_output_path.GetValue().strip() or "pcb_vcarve.dxf")
        default_dir = str(current.parent) if str(current.parent) != "." else ""
        with wx.FileDialog(
            self,
            message="Save Vectric VCarve DXF File",
            defaultDir=default_dir,
            defaultFile=current.name,
            wildcard="DXF Files (*.dxf)|*.dxf|All Files (*.*)|*.*",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        ) as file_dlg:
            if file_dlg.ShowModal() == wx.ID_OK:
                chosen = Path(file_dlg.GetPath())
                if chosen.suffix.lower() != ".dxf":
                    chosen = chosen.with_suffix(".dxf")
                self.txt_output_path.SetValue(str(chosen))

    def validate_and_build_settings(self) -> ExportSettings:
        """Parse and validate current widget values, raising ValueError on invalid input."""
        layer = self._layers[max(0, self.choice_layer.GetSelection())]
        mirror_x = bool(self.chk_mirror_x.GetValue())
        origin_mode = _ORIGIN_CHOICES[max(0, self.choice_origin.GetSelection())][0]
        pad_mode = _PAD_MODE_CHOICES[max(0, self.choice_pad_mode.GetSelection())][0]
        units = _UNIT_CHOICES[max(0, self.choice_units.GetSelection())][0]

        try:
            tool_dia = float(self.txt_tool_dia.GetValue().strip())
        except ValueError as exc:
            raise ValueError("Default Milling Bit diameter must be a valid number.") from exc
        if tool_dia <= 0.0 or tool_dia > 25.4:
            raise ValueError("Default Milling Bit diameter must be between 0.01 and 25.40 mm.")

        try:
            arc_tol = float(self.txt_arc_tol.GetValue().strip())
        except ValueError as exc:
            raise ValueError("Arc Tolerance must be a valid number.") from exc
        if arc_tol < 0.001 or arc_tol > 1.0:
            raise ValueError("Arc Tolerance must be between 0.001 and 1.000 mm.")

        pilot_dia = self._initial.pilot_hole_diameter_mm
        if pad_mode is PadHoleMode.PILOT:
            try:
                pilot_dia = float(self.txt_pilot_dia.GetValue().strip())
            except ValueError as exc:
                raise ValueError("Pilot Hole Diameter must be a valid number.") from exc
            if pilot_dia <= 0.0 or pilot_dia > 10.0:
                raise ValueError("Pilot Hole Diameter must be between 0.05 and 10.00 mm.")

        export_drills = bool(self.chk_export_drills.GetValue())
        include_vias = bool(self.chk_via_drills.GetValue())
        drill_tol = self._initial.drill_merge_tolerance_mm
        if export_drills:
            try:
                drill_tol = float(self.txt_drill_tol.GetValue().strip())
            except ValueError as exc:
                raise ValueError(
                    "Drill Snap / Merge Tolerance must be a valid number."
                ) from exc
            if drill_tol < 0.0 or drill_tol > 2.0:
                raise ValueError(
                    "Drill Snap / Merge Tolerance must be between 0.00 and 2.00 mm."
                )

        include_pocket = bool(self.chk_pocket_boundary.GetValue())
        pocket_offset = self._initial.pocket_boundary_offset_mm
        if include_pocket:
            try:
                pocket_offset = float(self.txt_pocket_offset.GetValue().strip())
            except ValueError as exc:
                raise ValueError(
                    "Pocket Boundary Offset must be a valid number."
                ) from exc
            if pocket_offset < -20.0 or pocket_offset > 20.0:
                raise ValueError(
                    "Pocket Boundary Offset must be between -20.00 and +20.00 mm."
                )

        export_svg = bool(self.chk_svg_preview.GetValue())
        run_dfm = bool(self.chk_run_dfm.GetValue())

        raw_path = self.txt_output_path.GetValue().strip()
        if not raw_path:
            raise ValueError("Please specify an output DXF file path.")

        out_path = Path(raw_path)
        if out_path.suffix.lower() != ".dxf":
            out_path = out_path.with_suffix(".dxf")

        return ExportSettings(
            copper_layer=layer,
            mirror_x=mirror_x,
            origin_mode=origin_mode,
            units=units,
            pad_hole_mode=pad_mode,
            pilot_hole_diameter_mm=pilot_dia,
            tool_diameter_mm=tool_dia,
            arc_tolerance_mm=arc_tol,
            export_drills=export_drills,
            include_via_drills=include_vias,
            drill_merge_tolerance_mm=drill_tol,
            include_pocket_boundary=include_pocket,
            pocket_boundary_offset_mm=pocket_offset,
            export_svg_preview=export_svg,
            run_dfm_check_before_export=run_dfm,
            fallback_aux_to_bbox=self._initial.fallback_aux_to_bbox,
            output_path=out_path,
        )

    def _on_dfm_check_clicked(self, _event: wx.CommandEvent) -> None:
        if self._board is None:
            return
        try:
            current_cfg = self.validate_and_build_settings()
        except ValueError as exc:
            wx.MessageBox(
                str(exc),
                "Invalid Export Settings",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            return

        from .geometry.dfm_check import run_dfm_check

        try:
            with wx.BusyCursor():
                report = run_dfm_check(self._board, current_cfg)
        except Exception as exc:
            wx.MessageBox(
                f"DFM clearance check failed:\n\n{exc}",
                "KiCad to VCarve — DFM Error",
                wx.OK | wx.ICON_ERROR,
                parent=self,
            )
            return

        icon = wx.ICON_INFORMATION if report.passed else wx.ICON_WARNING
        title = (
            "CNC Clearance Check — Passed"
            if report.passed
            else "CNC Clearance Check — Warnings Found"
        )
        wx.MessageBox(
            report.format_summary(units=current_cfg.units),
            title,
            wx.OK | icon,
            parent=self,
        )

    def _on_export_clicked(self, _event: wx.CommandEvent) -> None:
        try:
            self._validated_settings = self.validate_and_build_settings()
        except ValueError as exc:
            wx.MessageBox(
                str(exc),
                "Invalid Export Settings",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            return
        self.EndModal(wx.ID_OK)

    def get_settings(self) -> ExportSettings:
        """Return validated ExportSettings after ShowModal() == wx.ID_OK."""
        if self._validated_settings is not None:
            return self._validated_settings
        return self.validate_and_build_settings()
