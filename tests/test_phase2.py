"""Phase 2 automated test suite: PTH/NPTH/Via drills, oblong slots, drill snapping, pocket boundary, and SVG."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

import pcbnew
import wx

from plugins.config import ExportSettings, LayerNames, OriginMode, Units
from plugins.geometry.copper_union import extract_board_geometry
from plugins.geometry.extractor import cluster_drill_diameters_mm
from plugins.plugin import run_headless_export
from plugins.ui_dialog import VCarveExportDialog
from tests.test_phase0 import (
    assert_ring_passes_vector_validator,
    build_synthetic_test_board,
)


def build_phase2_drill_test_board() -> pcbnew.BOARD:
    """Extend synthetic board with PTH offset pad, NPTH mounting hole, rotated oblong slot, and via."""
    board = build_synthetic_test_board()
    fp = pcbnew.FOOTPRINT(board)

    # 1. PTH pad with 0.76 mm drill at (115, 100) AND a +1.5 mm copper X-offset
    #    (verifies drill circle uses true hole center (115, 100), not shifted copper center!)
    p_small = pcbnew.PAD(fp)
    p_small.SetNumber("3")
    p_small.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    p_small.SetShape(pcbnew.PAD_SHAPE_OVAL)
    p_small.SetLayerSet(pcbnew.LSET.AllCuMask())
    p_small.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(115), pcbnew.FromMM(100)))
    p_small.SetOffset(pcbnew.VECTOR2I(pcbnew.FromMM(1.5), pcbnew.FromMM(0)))
    p_small.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(3.5), pcbnew.FromMM(1.6)))
    p_small.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(0.76), pcbnew.FromMM(0.76)))
    fp.Add(p_small)

    # 2. PTH pad with 0.80 mm drill at (120, 100)
    p_std = pcbnew.PAD(fp)
    p_std.SetNumber("4")
    p_std.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    p_std.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    p_std.SetLayerSet(pcbnew.LSET.AllCuMask())
    p_std.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(120), pcbnew.FromMM(100)))
    p_std.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(1.8), pcbnew.FromMM(1.8)))
    p_std.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(0.80), pcbnew.FromMM(0.80)))
    fp.Add(p_std)

    # 3. NPTH M3 mounting hole (3.20 mm) at (105, 85)
    p_mount = pcbnew.PAD(fp)
    p_mount.SetNumber("MP1")
    p_mount.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
    p_mount.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    p_mount.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(105), pcbnew.FromMM(85)))
    p_mount.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(3.20), pcbnew.FromMM(3.20)))
    p_mount.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(3.20), pcbnew.FromMM(3.20)))
    fp.Add(p_mount)

    # 4. Oblong / Oval DC-jack slot pad (2.80 x 1.10 mm) rotated 45 degrees at (135, 102)
    p_slot = pcbnew.PAD(fp)
    p_slot.SetNumber("SH1")
    p_slot.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    p_slot.SetShape(pcbnew.PAD_SHAPE_OVAL)
    p_slot.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_OBLONG)
    p_slot.SetLayerSet(pcbnew.LSET.AllCuMask())
    p_slot.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(135), pcbnew.FromMM(102)))
    p_slot.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(3.80), pcbnew.FromMM(2.10)))
    p_slot.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(2.80), pcbnew.FromMM(1.10)))
    p_slot.SetOrientationDegrees(45.0)
    fp.Add(p_slot)

    # 5. Degenerate oblong pad where dx == dy == 1.00 mm (should classify as circular drill)
    p_degen = pcbnew.PAD(fp)
    p_degen.SetNumber("5")
    p_degen.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    p_degen.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    p_degen.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_OBLONG)
    p_degen.SetLayerSet(pcbnew.LSET.AllCuMask())
    p_degen.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(130), pcbnew.FromMM(100)))
    p_degen.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(2.0), pcbnew.FromMM(2.0)))
    p_degen.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(1.00), pcbnew.FromMM(1.00)))
    fp.Add(p_degen)

    board.Add(fp)

    # 6. Via with 0.40 mm drill at (118, 92)
    via = pcbnew.PCB_VIA(board)
    via.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(118), pcbnew.FromMM(92)))
    via.SetWidth(pcbnew.FromMM(0.90))
    via.SetDrill(pcbnew.FromMM(0.40))
    board.Add(via)

    return board


class Phase2DrillAndLayerTests(unittest.TestCase):
    _app: wx.App | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = wx.GetApp() or wx.App(False)
        cls.board = build_phase2_drill_test_board()

    def test_cluster_drill_diameters_snaps_to_largest_without_chain_drift(self) -> None:
        # 0.76 & 0.80 are 0.04 apart (<= 0.05) -> both snap UP to 0.80 mm
        # 0.84 is 0.08 above 0.76 (> 0.05 span from cluster start 0.76) -> starts its own cluster!
        mapping = cluster_drill_diameters_mm(
            [0.76, 0.80, 0.84, 1.00, 3.20],
            merge_tolerance_mm=0.05,
        )
        self.assertEqual(mapping[0.76], 0.80)
        self.assertEqual(mapping[0.80], 0.80)
        self.assertEqual(mapping[0.84], 0.84)
        self.assertEqual(mapping[1.00], 1.00)
        self.assertEqual(mapping[3.20], 3.20)

    def test_pth_npth_via_drills_and_rotated_oblong_slots(self) -> None:
        # Exact drill sizes (tolerance = 0.0), B.Cu mirrored around X=[100..150], Y=[80..110]
        cfg = ExportSettings(
            copper_layer="B.Cu",
            mirror_x=True,
            origin_mode=OriginMode.BBOX_BOTTOM_LEFT,
            export_drills=True,
            include_via_drills=True,
            drill_merge_tolerance_mm=0.0,
        )
        geom = extract_board_geometry(self.board, cfg)

        # Circular drills expected:
        # - 0.40 mm: 1 via
        # - 0.76 mm: 1 offset PTH pad at KiCad (115, 100) -> Mirrored VCarve (150-115=35, 110-100=10)
        # - 0.80 mm: 1 PTH pad
        # - 1.00 mm: 3 PTH pads (pad1, pad2 from base board + degenerate oblong pad5)
        # - 3.20 mm: 1 NPTH M3 mounting hole at KiCad (105, 85) -> Mirrored VCarve (45, 25)
        by_layer = {g.layer_name: g for g in geom.drill_groups}
        self.assertEqual(
            sorted(by_layer.keys()),
            [
                "DRILL_0.40mm",
                "DRILL_0.76mm",
                "DRILL_0.80mm",
                "DRILL_1.00mm",
                "DRILL_3.20mm",
            ],
        )
        self.assertEqual(len(by_layer["DRILL_0.40mm"].centers), 1)
        self.assertEqual(len(by_layer["DRILL_1.00mm"].centers), 3)
        self.assertEqual(geom.total_drill_holes, 7)

        # Verify offset pad drill center is at true hole center (35.0, 10.0), NOT copper center!
        pt_076 = by_layer["DRILL_0.76mm"].centers[0]
        self.assertAlmostEqual(pt_076[0], 35.0, places=4)
        self.assertAlmostEqual(pt_076[1], 10.0, places=4)

        # Verify NPTH mounting hole position
        pt_320 = by_layer["DRILL_3.20mm"].centers[0]
        self.assertAlmostEqual(pt_320[0], 45.0, places=4)
        self.assertAlmostEqual(pt_320[1], 25.0, places=4)

        # Internal cutouts (MILL_SLOTS) should now contain BOTH the Edge.Cuts slot AND the 45-deg oblong pad slot
        self.assertEqual(len(geom.internal_cutouts), 2)
        for slot_ring in geom.internal_cutouts:
            assert_ring_passes_vector_validator(self, slot_ring)

    def test_drill_merge_tolerance_omitting_vias_and_inch_units(self) -> None:
        cfg = ExportSettings(
            export_drills=True,
            include_via_drills=False,
            drill_merge_tolerance_mm=0.05,
            units=Units.INCH,
        )
        geom = extract_board_geometry(self.board, cfg)

        # Via (0.40 mm) excluded; 0.76 mm + 0.80 mm merged into 0.80 mm (0.0315 in)
        self.assertEqual(len(geom.drill_groups), 3)
        self.assertEqual(geom.total_drill_holes, 6)
        merged_grp = geom.drill_groups[0]
        self.assertAlmostEqual(merged_grp.diameter_mm, 0.80, places=4)
        self.assertAlmostEqual(merged_grp.diameter_units, 0.80 / 25.4, places=5)
        self.assertEqual(merged_grp.layer_name, "DRILL_0.0315in")
        self.assertEqual(len(merged_grp.centers), 2)
        self.assertEqual(merged_grp.merged_from_mm, [0.76, 0.80])

    def test_dxf_circles_pocket_boundary_and_svg_exporter(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dxf = Path(tmpdir) / "phase2_vcarve.dxf"
            cfg = ExportSettings(
                include_pocket_boundary=True,
                pocket_boundary_offset_mm=-0.40,
                export_svg_preview=True,
                output_path=out_dxf,
            )
            saved_dxf, geom = run_headless_export(self.board, cfg)
            saved_svg = saved_dxf.with_suffix(".svg")

            self.assertTrue(saved_dxf.is_file())
            self.assertTrue(saved_svg.is_file())

            # 1. Verify COPPER_POCKET_BOUNDARY inset by 0.40 mm from 50x30 board -> [0.40..49.60] x [0.40..29.60]
            self.assertEqual(len(geom.pocket_boundaries), 1)
            pb = geom.pocket_boundaries[0]
            assert_ring_passes_vector_validator(self, pb)
            xs = [p[0] for p in pb]
            ys = [p[1] for p in pb]
            self.assertAlmostEqual(min(xs), 0.40, places=2)
            self.assertAlmostEqual(max(xs), 49.60, places=2)
            self.assertAlmostEqual(min(ys), 0.40, places=2)
            self.assertAlmostEqual(max(ys), 29.60, places=2)

            # 2. Verify DXF contains CIRCLE entities and COPPER_POCKET_BOUNDARY layer
            raw_lines = [
                ln.strip() for ln in saved_dxf.read_text(encoding="ascii").splitlines()
            ]
            pairs = [
                (int(raw_lines[i]), raw_lines[i + 1])
                for i in range(0, len(raw_lines), 2)
            ]
            circle_count = sum(1 for p in pairs if p == (0, "CIRCLE"))
            self.assertEqual(circle_count, geom.total_drill_holes)
            self.assertIn((8, LayerNames.COPPER_POCKET_BOUNDARY), pairs)
            self.assertIn((8, "DRILL_0.80mm"), pairs)
            self.assertIn((8, "DRILL_3.20mm"), pairs)

            # 3. Verify SVG is well-formed XML with expected semantic layer <g> groups & <circle> nodes
            tree = ET.parse(saved_svg)
            root = tree.getroot()
            ns = {"svg": "http://www.w3.org/2000/svg"}
            group_ids = {
                g.attrib.get("id") for g in root.findall("svg:g", ns)
            }
            self.assertIn(LayerNames.BOARD_OUTLINE, group_ids)
            self.assertIn(LayerNames.COPPER_POCKET_BOUNDARY, group_ids)
            self.assertIn(LayerNames.COPPER_TRACES, group_ids)
            self.assertIn(LayerNames.MILL_SLOTS, group_ids)
            self.assertIn("DRILL_0.80mm", group_ids)
            self.assertIn("DRILL_3.20mm", group_ids)

            svg_circles = root.findall(".//svg:circle", ns)
            self.assertEqual(len(svg_circles), geom.total_drill_holes)

    def test_phase2_dialog_controls_and_validation(self) -> None:
        dlg = VCarveExportDialog(
            parent=None,
            initial_settings=ExportSettings(),
            default_output_path=Path("p2.dxf"),
        )
        try:
            self.assertTrue(dlg.chk_export_drills.GetValue())
            self.assertTrue(dlg.chk_via_drills.IsEnabled())
            self.assertFalse(dlg.txt_pocket_offset.IsEnabled())

            # Unchecking export_drills disables via & tolerance fields
            dlg.chk_export_drills.SetValue(False)
            dlg._on_drill_toggle(wx.CommandEvent(wx.wxEVT_CHECKBOX))
            self.assertFalse(dlg.chk_via_drills.IsEnabled())
            self.assertFalse(dlg.txt_drill_tol.IsEnabled())

            # Checking pocket boundary enables offset field
            dlg.chk_pocket_boundary.SetValue(True)
            dlg._on_pocket_toggle(wx.CommandEvent(wx.wxEVT_CHECKBOX))
            self.assertTrue(dlg.txt_pocket_offset.IsEnabled())
            dlg.txt_pocket_offset.SetValue("-0.40")
            dlg.chk_svg_preview.SetValue(True)

            cfg = dlg.validate_and_build_settings()
            self.assertFalse(cfg.export_drills)
            self.assertTrue(cfg.include_pocket_boundary)
            self.assertAlmostEqual(cfg.pocket_boundary_offset_mm, -0.40, places=3)
            self.assertTrue(cfg.export_svg_preview)
        finally:
            dlg.Destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
