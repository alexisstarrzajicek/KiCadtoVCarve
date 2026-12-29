"""Phase 3 automated test suite: 0.80 mm CNC DFM clearance & slot checks, per-project JSON config, and UI controls."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import pcbnew
import wx

from plugins.config import (
    ExportSettings,
    OriginMode,
    PadHoleMode,
    Units,
    load_project_settings,
    project_config_path_for_board,
    save_project_settings,
)
from plugins.geometry.dfm_check import run_dfm_check
from plugins.ui_dialog import VCarveExportDialog


def _make_board_with_outline(width_mm: float = 40.0, height_mm: float = 30.0) -> pcbnew.BOARD:
    """Create a bare board with a rectangular Edge.Cuts outline at (100, 100)."""
    board = pcbnew.BOARD()
    pts = [
        (100.0, 100.0),
        (100.0 + width_mm, 100.0),
        (100.0 + width_mm, 100.0 + height_mm),
        (100.0, 100.0 + height_mm),
    ]
    for i in range(4):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % 4]
        seg = pcbnew.PCB_SHAPE(board)
        seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
        seg.SetLayer(pcbnew.Edge_Cuts)
        seg.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1)))
        seg.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), pcbnew.FromMM(y2)))
        board.Add(seg)
    return board


def _add_two_dip_pads_board(pad_diameter_mm: float, same_net: bool = False) -> pcbnew.BOARD:
    """Create a 2.54 mm pitch 2-pin footprint on B.Cu to test 0.80 mm bit DFM checks."""
    board = _make_board_with_outline(40.0, 30.0)
    net1 = pcbnew.NETINFO_ITEM(board, "PIN1_NET")
    net2 = pcbnew.NETINFO_ITEM(board, "PIN2_NET")
    board.Add(net1)
    board.Add(net2)

    fp = pcbnew.FOOTPRINT(board)
    fp.SetReference("U1")

    for idx, (x_mm, net) in enumerate(
        [(110.0, net1), (112.54, net1 if same_net else net2)], start=1
    ):
        pad = pcbnew.PAD(fp)
        pad.SetNumber(str(idx))
        pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
        pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
        pad.SetLayerSet(pcbnew.LSET.AllCuMask())
        pad.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x_mm), pcbnew.FromMM(115.0)))
        pad.SetSize(
            pcbnew.VECTOR2I(
                pcbnew.FromMM(pad_diameter_mm), pcbnew.FromMM(pad_diameter_mm)
            )
        )
        pad.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(0.80), pcbnew.FromMM(0.80)))
        pad.SetNet(net)
        fp.Add(pad)

    board.Add(fp)
    return board


class Phase3DfmAndConfigTests(unittest.TestCase):
    _app: wx.App | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = wx.GetApp() or wx.App(False)

    def test_dip_254_pitch_passes_with_160mm_pads_and_warns_with_180mm_pads(self) -> None:
        cfg = ExportSettings(tool_diameter_mm=0.80, copper_layer="B.Cu", mirror_x=True)

        # 1) 1.60 mm pads @ 2.54 mm pitch -> 0.94 mm gap (>= 0.80 mm bit) -> PASS
        board_pass = _add_two_dip_pads_board(pad_diameter_mm=1.60)
        rep_pass = run_dfm_check(board_pass, cfg)
        self.assertTrue(rep_pass.passed)
        self.assertIsNotNone(rep_pass.min_copper_gap_mm)
        assert rep_pass.min_copper_gap_mm is not None
        self.assertAlmostEqual(rep_pass.min_copper_gap_mm, 0.94, places=2)
        self.assertIn("DFM CHECK PASSED", rep_pass.format_summary())

        # 2) 1.80 mm pads @ 2.54 mm pitch -> 0.74 mm gap (< 0.80 mm bit) -> WARN
        board_warn = _add_two_dip_pads_board(pad_diameter_mm=1.80)
        rep_warn = run_dfm_check(board_warn, cfg)
        self.assertFalse(rep_warn.passed)
        self.assertEqual(len(rep_warn.clearance_violations), 1)
        v = rep_warn.clearance_violations[0]
        self.assertAlmostEqual(v.gap_mm, 0.74, places=2)
        self.assertEqual({v.net_a, v.net_b}, {"PIN1_NET", "PIN2_NET"})
        # Gap midpoint in KiCad is X = (110.0 + 112.54)/2 = 111.27, Y = 115.0
        # On 40x30 board at (100..140, 100..130) with mirror_x=True -> VCarve X = 140 - 111.27 = 28.73, Y = 130 - 115 = 15.0
        self.assertAlmostEqual(v.location_vcarve[0], 28.73, delta=0.2)
        self.assertAlmostEqual(v.location_vcarve[1], 15.00, delta=0.2)
        self.assertIn("DFM WARNING", rep_warn.format_summary())

        # 3) Same-net 1.80 mm pads @ 2.54 mm pitch -> allowed without warning!
        board_same = _add_two_dip_pads_board(pad_diameter_mm=1.80, same_net=True)
        rep_same = run_dfm_check(board_same, cfg)
        self.assertTrue(rep_same.passed)

    def test_unconnected_islands_zone_clearance_and_narrow_slots_are_flagged(self) -> None:
        board = _make_board_with_outline(40.0, 30.0)

        # Two un-netted (net == 0) pads separated by 0.50 mm gap
        fp = pcbnew.FOOTPRINT(board)
        fp.SetReference("J1")
        for idx, x_mm in enumerate([108.0, 110.0], start=1):
            p = pcbnew.PAD(fp)
            p.SetNumber(str(idx))
            p.SetShape(pcbnew.PAD_SHAPE_RECT)
            p.SetLayerSet(pcbnew.LSET.AllCuMask())
            p.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x_mm), pcbnew.FromMM(110.0)))
            p.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(1.50), pcbnew.FromMM(1.50)))
            fp.Add(p)

        # Narrow 2.40 x 0.65 mm oblong slot pad (< 0.80 mm bit)
        slot_pad = pcbnew.PAD(fp)
        slot_pad.SetNumber("SH1")
        slot_pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
        slot_pad.SetShape(pcbnew.PAD_SHAPE_OVAL)
        slot_pad.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_OBLONG)
        slot_pad.SetLayerSet(pcbnew.LSET.AllCuMask())
        slot_pad.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(125.0), pcbnew.FromMM(115.0)))
        slot_pad.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(3.40), pcbnew.FromMM(1.65)))
        slot_pad.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(2.40), pcbnew.FromMM(0.65)))
        fp.Add(slot_pad)
        board.Add(fp)

        # Narrow 5.00 x 0.60 mm internal Edge.Cuts slot (< 0.80 mm bit)
        cut_pts = [(120.0, 122.0), (125.0, 122.0), (125.0, 122.60), (120.0, 122.60)]
        for i in range(4):
            x1, y1 = cut_pts[i]
            x2, y2 = cut_pts[(i + 1) % 4]
            seg = pcbnew.PCB_SHAPE(board)
            seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
            seg.SetLayer(pcbnew.Edge_Cuts)
            seg.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1)))
            seg.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), pcbnew.FromMM(y2)))
            board.Add(seg)

        rep = run_dfm_check(board, ExportSettings(tool_diameter_mm=0.80))
        self.assertFalse(rep.passed)
        self.assertEqual(len(rep.clearance_violations), 1)
        self.assertAlmostEqual(rep.clearance_violations[0].gap_mm, 0.50, places=2)
        self.assertEqual(len(rep.slot_violations), 2)
        widths = sorted(sv.estimated_width_mm for sv in rep.slot_violations)
        self.assertAlmostEqual(widths[0], 0.60, places=1)
        self.assertAlmostEqual(widths[1], 0.65, places=2)

    def test_project_config_json_persistence_and_corrupt_file_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pcb_file = Path(tmpdir) / "amp_board.kicad_pcb"
            cfg_path = project_config_path_for_board(pcb_file)
            self.assertEqual(cfg_path, Path(tmpdir) / "amp_board.vcarve.json")
            self.assertIsNone(project_config_path_for_board(""))

            original = ExportSettings(
                copper_layer="F.Cu",
                mirror_x=False,
                origin_mode=OriginMode.BBOX_CENTER,
                units=Units.INCH,
                pad_hole_mode=PadHoleMode.PILOT,
                pilot_hole_diameter_mm=0.35,
                tool_diameter_mm=0.60,
                arc_tolerance_mm=0.005,
                export_drills=True,
                include_via_drills=False,
                drill_merge_tolerance_mm=0.10,
                include_pocket_boundary=True,
                pocket_boundary_offset_mm=-0.50,
                export_svg_preview=True,
                run_dfm_check_before_export=False,
                output_path=Path(tmpdir) / "custom_out.dxf",
            )
            assert cfg_path is not None
            save_project_settings(original, cfg_path)
            loaded = load_project_settings(cfg_path)
            self.assertEqual(loaded, original)

            # Corrupt JSON gracefully returns None rather than crashing KiCad
            cfg_path.write_text("{corrupt json...", encoding="utf-8")
            self.assertIsNone(load_project_settings(cfg_path))

            # Unknown enum values fall back to locked-in project defaults
            restored = ExportSettings.from_json_dict(
                {"origin_mode": "non_existent_mode", "tool_diameter_mm": 0.80}
            )
            self.assertEqual(restored.origin_mode, OriginMode.BBOX_BOTTOM_LEFT)
            self.assertAlmostEqual(restored.tool_diameter_mm, 0.80, places=3)

    def test_phase3_dialog_dfm_controls(self) -> None:
        board = _add_two_dip_pads_board(pad_diameter_mm=1.60)

        dlg_no_board = VCarveExportDialog(
            parent=None,
            initial_settings=ExportSettings(),
            default_output_path=Path("a.dxf"),
            board=None,
        )
        try:
            self.assertFalse(dlg_no_board.btn_dfm_check.IsEnabled())
            self.assertTrue(dlg_no_board.chk_run_dfm.GetValue())
        finally:
            dlg_no_board.Destroy()

        dlg_with_board = VCarveExportDialog(
            parent=None,
            initial_settings=ExportSettings(),
            default_output_path=Path("b.dxf"),
            board=board,
        )
        try:
            self.assertTrue(dlg_with_board.btn_dfm_check.IsEnabled())
            dlg_with_board.chk_run_dfm.SetValue(False)
            cfg = dlg_with_board.validate_and_build_settings()
            self.assertFalse(cfg.run_dfm_check_before_export)
        finally:
            dlg_with_board.Destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
