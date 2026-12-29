"""Phase 1.6 automated wxPython UI dialog and board summary tests."""

from __future__ import annotations

from pathlib import Path
import unittest

import wx

from plugins.config import ExportSettings, OriginMode, PadHoleMode, Units
from plugins.plugin import format_board_summary
from plugins.ui_dialog import VCarveExportDialog, discover_board_copper_layers
from tests.test_phase0 import build_synthetic_test_board


class Phase16ExportDialogTests(unittest.TestCase):
    _app: wx.App | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = wx.GetApp() or wx.App(False)
        cls.board = build_synthetic_test_board()

    def test_dialog_locked_in_defaults_and_pilot_enable_state(self) -> None:
        default_out = Path(r"G:\KICADtoVCARVE\sample_vcarve.dxf")
        layers = discover_board_copper_layers(self.board)
        summary = format_board_summary(self.board)
        self.assertIn("50.00 x 30.00 mm", summary)
        self.assertEqual(layers[:2], ["B.Cu", "F.Cu"])

        dlg = VCarveExportDialog(
            parent=None,
            initial_settings=ExportSettings(),
            default_output_path=default_out,
            copper_layers=layers,
            board_summary=summary,
        )
        try:
            self.assertFalse(dlg.txt_pilot_dia.IsEnabled())
            cfg = dlg.validate_and_build_settings()
            self.assertEqual(cfg.copper_layer, "B.Cu")
            self.assertTrue(cfg.mirror_x)
            self.assertEqual(cfg.origin_mode, OriginMode.BBOX_BOTTOM_LEFT)
            self.assertEqual(cfg.pad_hole_mode, PadHoleMode.SOLID)
            self.assertAlmostEqual(cfg.tool_diameter_mm, 0.80, places=4)
            self.assertEqual(cfg.units, Units.MM)
            self.assertAlmostEqual(cfg.arc_tolerance_mm, 0.01, places=4)
            self.assertEqual(cfg.output_path, default_out)
        finally:
            dlg.Destroy()

    def test_layer_switch_auto_toggles_mirror_until_manual_override(self) -> None:
        dlg = VCarveExportDialog(
            parent=None,
            initial_settings=ExportSettings(),
            default_output_path=Path("out.dxf"),
            copper_layers=["B.Cu", "F.Cu"],
        )
        try:
            self.assertTrue(dlg.chk_mirror_x.GetValue())

            # Select F.Cu -> Mirror X auto-unchecks
            dlg.choice_layer.SetSelection(1)
            dlg._on_layer_changed(wx.CommandEvent(wx.wxEVT_CHOICE))
            self.assertFalse(dlg.chk_mirror_x.GetValue())

            # Select B.Cu -> Mirror X auto-checks again
            dlg.choice_layer.SetSelection(0)
            dlg._on_layer_changed(wx.CommandEvent(wx.wxEVT_CHOICE))
            self.assertTrue(dlg.chk_mirror_x.GetValue())

            # Manual override: user forces Mirror X = True on F.Cu
            dlg.choice_layer.SetSelection(1)
            dlg._on_layer_changed(wx.CommandEvent(wx.wxEVT_CHOICE))
            dlg.chk_mirror_x.SetValue(True)
            dlg._on_mirror_toggled(wx.CommandEvent(wx.wxEVT_CHECKBOX))

            # Switching layers no longer clobbers user's manual mirror choice
            dlg.choice_layer.SetSelection(0)
            dlg._on_layer_changed(wx.CommandEvent(wx.wxEVT_CHOICE))
            dlg.choice_layer.SetSelection(1)
            dlg._on_layer_changed(wx.CommandEvent(wx.wxEVT_CHOICE))
            self.assertTrue(dlg.chk_mirror_x.GetValue())
        finally:
            dlg.Destroy()

    def test_pilot_mode_and_input_validation(self) -> None:
        dlg = VCarveExportDialog(
            parent=None,
            initial_settings=ExportSettings(),
            default_output_path=Path("board_out"),
            copper_layers=["B.Cu", "F.Cu"],
        )
        try:
            # Enable Etched Pilot Holes (index 1)
            dlg.choice_pad_mode.SetSelection(1)
            dlg._on_pad_mode_changed(wx.CommandEvent(wx.wxEVT_CHOICE))
            self.assertTrue(dlg.txt_pilot_dia.IsEnabled())
            dlg.txt_pilot_dia.SetValue("0.35")

            # Missing .dxf suffix should be appended automatically
            cfg = dlg.validate_and_build_settings()
            self.assertEqual(cfg.pad_hole_mode, PadHoleMode.PILOT)
            self.assertAlmostEqual(cfg.pilot_hole_diameter_mm, 0.35, places=4)
            self.assertEqual(cfg.output_path, Path("board_out.dxf"))

            # Invalid tool diameter -> raises ValueError
            dlg.txt_tool_dia.SetValue("0")
            with self.assertRaises(ValueError):
                dlg.validate_and_build_settings()
            dlg.txt_tool_dia.SetValue("0.80")

            # Invalid arc tolerance -> raises ValueError
            dlg.txt_arc_tol.SetValue("-0.01")
            with self.assertRaises(ValueError):
                dlg.validate_and_build_settings()
            dlg.txt_arc_tol.SetValue("0.010")

            # Empty output path -> raises ValueError
            dlg.txt_output_path.SetValue("   ")
            with self.assertRaises(ValueError):
                dlg.validate_and_build_settings()
        finally:
            dlg.Destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
