"""Phase 0 automated test suite: coordinates, SHAPE_POLY_SET union, and VCarve DXF validation."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import pcbnew

from plugins.config import ExportSettings, LayerNames, OriginMode, PadHoleMode, Units
from plugins.exporters.dxf_writer import DxfDocument, export_geometry_to_dxf
from plugins.geometry.coords import (
    BoundingBoxNM,
    CoordinateTransformer,
    Point2D,
    clean_closed_ring,
    mm_to_nm,
    signed_ring_area,
)
from plugins.geometry.copper_union import (
    extract_board_geometry,
    flatten_copper_contours,
)
from plugins.plugin import KiCadToVCarvePlugin, run_headless_export


def _segments_properly_intersect(
    a1: Point2D, a2: Point2D, b1: Point2D, b2: Point2D, eps: float = 1e-7
) -> bool:
    """Return True if segment a1-a2 crosses or improperly overlaps segment b1-b2."""

    def cross(o: Point2D, p: Point2D, q: Point2D) -> float:
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    # Bounding-box quick reject
    if (
        max(a1[0], a2[0]) < min(b1[0], b2[0]) - eps
        or max(b1[0], b2[0]) < min(a1[0], a2[0]) - eps
        or max(a1[1], a2[1]) < min(b1[1], b2[1]) - eps
        or max(b1[1], b2[1]) < min(a1[1], a2[1]) - eps
    ):
        return False

    d1 = cross(a1, a2, b1)
    d2 = cross(a1, a2, b2)
    d3 = cross(b1, b2, a1)
    d4 = cross(b1, b2, a2)

    if ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and (
        (d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)
    ):
        return True
    return False


def assert_ring_passes_vector_validator(
    test_case: unittest.TestCase,
    ring: list[Point2D],
    min_span: float = 1e-6,
) -> None:
    """Emulate Vectric VCarve's Vector Validator on a closed contour."""
    n = len(ring)
    test_case.assertGreaterEqual(n, 3, "Closed contour must have at least 3 vertices")

    # 1. Check for zero-length spans (including closing span N-1 -> 0)
    for i in range(n):
        p1 = ring[i]
        p2 = ring[(i + 1) % n]
        span_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        test_case.assertGreaterEqual(
            span_len,
            min_span,
            f"Zero-length span detected between vertex {i} and {(i + 1) % n}",
        )

    # 2. Check for self-intersections among non-adjacent edges
    for i in range(n):
        a1, a2 = ring[i], ring[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue  # Adjacent at vertex 0
            b1, b2 = ring[j], ring[(j + 1) % n]
            test_case.assertFalse(
                _segments_properly_intersect(a1, a2, b1, b2),
                f"Self-intersection detected between edge {i} and edge {j}",
            )


def build_synthetic_test_board() -> pcbnew.BOARD:
    """Construct an in-memory KiCad 10 PCB with tracks, arcs, pads, zone, and cutout."""
    board = pcbnew.BOARD()

    # 1. Outer Edge.Cuts: 50 mm x 30 mm board positioned at KiCad (100, 80) -> (150, 110)
    outer_pts = [(100, 80), (150, 80), (150, 110), (100, 110)]
    for i in range(4):
        x1, y1 = outer_pts[i]
        x2, y2 = outer_pts[(i + 1) % 4]
        seg = pcbnew.PCB_SHAPE(board)
        seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
        seg.SetLayer(pcbnew.Edge_Cuts)
        seg.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1)))
        seg.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), pcbnew.FromMM(y2)))
        board.Add(seg)

    # Internal Edge.Cuts slot: 6 mm x 3 mm cutout at (138, 92) -> (144, 95)
    slot_pts = [(138, 92), (144, 92), (144, 95), (138, 95)]
    for i in range(4):
        x1, y1 = slot_pts[i]
        x2, y2 = slot_pts[(i + 1) % 4]
        seg = pcbnew.PCB_SHAPE(board)
        seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
        seg.SetLayer(pcbnew.Edge_Cuts)
        seg.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1)))
        seg.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), pcbnew.FromMM(y2)))
        board.Add(seg)

    # Nets
    net_sig = pcbnew.NETINFO_ITEM(board, "SIG1")
    net_gnd = pcbnew.NETINFO_ITEM(board, "GND")
    board.Add(net_sig)
    board.Add(net_gnd)

    # 2. Two THT pads on SIG1 connected by a straight track + curved arc on B.Cu
    fp = pcbnew.FOOTPRINT(board)

    pad1 = pcbnew.PAD(fp)
    pad1.SetNumber("1")
    pad1.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    pad1.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    pad1.SetLayerSet(pcbnew.LSET.AllCuMask())
    pad1.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(110), pcbnew.FromMM(95)))
    pad1.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(2.2), pcbnew.FromMM(2.2)))
    pad1.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(1.0), pcbnew.FromMM(1.0)))
    pad1.SetNet(net_sig)
    fp.Add(pad1)

    pad2 = pcbnew.PAD(fp)
    pad2.SetNumber("2")
    pad2.SetShape(pcbnew.PAD_SHAPE_ROUNDRECT)
    pad2.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    pad2.SetLayerSet(pcbnew.LSET.AllCuMask())
    pad2.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(125), pcbnew.FromMM(90)))
    pad2.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(2.4), pcbnew.FromMM(2.0)))
    pad2.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(1.0), pcbnew.FromMM(1.0)))
    pad2.SetNet(net_sig)
    fp.Add(pad2)

    board.Add(fp)

    # Straight track from (110, 95) -> (120, 95) on B.Cu
    trk = pcbnew.PCB_TRACK(board)
    trk.SetLayer(pcbnew.B_Cu)
    trk.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(110), pcbnew.FromMM(95)))
    trk.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(120), pcbnew.FromMM(95)))
    trk.SetWidth(pcbnew.FromMM(0.9))
    trk.SetNet(net_sig)
    board.Add(trk)

    # Arc track from (120, 95) -> (125, 90) through midpoint ~(123.535, 93.535) on B.Cu
    arc = pcbnew.PCB_ARC(board)
    arc.SetLayer(pcbnew.B_Cu)
    arc.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(120), pcbnew.FromMM(95)))
    arc.SetMid(pcbnew.VECTOR2I(pcbnew.FromMM(123.535534), pcbnew.FromMM(93.535534)))
    arc.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(125), pcbnew.FromMM(90)))
    arc.SetWidth(pcbnew.FromMM(0.9))
    arc.SetNet(net_sig)
    board.Add(arc)

    # 3. Filled GND copper zone on B.Cu surrounding SIG1 with 1.2 mm clearance (> 0.8 mm bit)
    zone = pcbnew.ZONE(board)
    zone.SetLayer(pcbnew.B_Cu)
    zone.SetNet(net_gnd)
    zone.SetLocalClearance(pcbnew.FromMM(1.2))
    z_out = zone.Outline()
    z_out.NewOutline()
    for zx, zy in [(104, 84), (132, 84), (132, 106), (104, 106)]:
        z_out.Append(pcbnew.FromMM(zx), pcbnew.FromMM(zy))
    board.Add(zone)

    filler = pcbnew.ZONE_FILLER(board)
    z_list = pcbnew.ZONES()
    z_list.append(zone)
    filler.Fill(z_list)

    return board


class Phase0CoordinateTests(unittest.TestCase):
    def setUp(self) -> None:
        # 50x30 mm board placed at KiCad X=[100..150], Y=[80..110]
        self.bbox = BoundingBoxNM(
            min_x_nm=mm_to_nm(100.0),
            min_y_nm=mm_to_nm(80.0),
            max_x_nm=mm_to_nm(150.0),
            max_y_nm=mm_to_nm(110.0),
        )

    def test_bottom_left_origin_unmirrored_and_mirrored(self) -> None:
        tf_top = CoordinateTransformer(
            self.bbox,
            origin_mode=OriginMode.BBOX_BOTTOM_LEFT,
            units=Units.MM,
            mirror_x=False,
        )
        # KiCad bottom-left is (min_x=100, max_y=110) -> VCarve (0, 0)
        self.assertEqual(tf_top.to_vcarve(mm_to_nm(100), mm_to_nm(110)), (0.0, 0.0))
        # KiCad top-right is (max_x=150, min_y=80) -> VCarve (50, 30)
        self.assertEqual(tf_top.to_vcarve(mm_to_nm(150), mm_to_nm(80)), (50.0, 30.0))

        # When B.Cu is mirrored horizontally, physical bottom-left STILL stays at (0, 0)!
        tf_bot = CoordinateTransformer(
            self.bbox,
            origin_mode=OriginMode.BBOX_BOTTOM_LEFT,
            units=Units.MM,
            mirror_x=True,
        )
        self.assertEqual(tf_bot.to_vcarve(mm_to_nm(150), mm_to_nm(110)), (0.0, 0.0))
        self.assertEqual(tf_bot.to_vcarve(mm_to_nm(100), mm_to_nm(80)), (50.0, 30.0))

    def test_center_and_aux_origins_and_inch_conversion(self) -> None:
        tf_center = CoordinateTransformer(
            self.bbox,
            origin_mode=OriginMode.BBOX_CENTER,
            units=Units.INCH,
            mirror_x=False,
        )
        cx, cy = tf_center.to_vcarve(mm_to_nm(125.0), mm_to_nm(95.0))
        self.assertAlmostEqual(cx, 0.0, places=7)
        self.assertAlmostEqual(cy, 0.0, places=7)

        x_in, _ = tf_center.to_vcarve(mm_to_nm(150.4), mm_to_nm(95.0))
        self.assertAlmostEqual(x_in, 1.0, places=6)

        # Aux origin fallback when unset (0,0)
        tf_aux_fallback = CoordinateTransformer(
            self.bbox,
            origin_mode=OriginMode.KICAD_AUX_ORIGIN,
            aux_origin_nm=(0, 0),
            fallback_aux_to_bbox=True,
        )
        self.assertEqual(
            tf_aux_fallback.effective_origin_mode, OriginMode.BBOX_BOTTOM_LEFT
        )

        # Explicit Aux origin at (100, 110)
        tf_aux = CoordinateTransformer(
            self.bbox,
            origin_mode=OriginMode.KICAD_AUX_ORIGIN,
            aux_origin_nm=(mm_to_nm(100), mm_to_nm(110)),
            mirror_x=False,
        )
        self.assertEqual(tf_aux.to_vcarve(mm_to_nm(100), mm_to_nm(110)), (0.0, 0.0))

    def test_clean_closed_ring_removes_duplicates_and_collinear_points(self) -> None:
        dirty = [
            (0.0, 0.0),
            (5.0, 0.0),   # collinear midpoint
            (10.0, 0.0),
            (10.0, 0.0),  # consecutive duplicate
            (10.0, 10.0),
            (0.0, 10.0),
            (0.0, 0.0),   # closing duplicate of start vertex
        ]
        cleaned = clean_closed_ring(dirty)
        self.assertEqual(len(cleaned), 4)


class Phase0CopperUnionAndDxfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.board = build_synthetic_test_board()

    def test_solid_pads_copper_union_and_zone_hole_healing(self) -> None:
        settings = ExportSettings(
            copper_layer="B.Cu",
            mirror_x=True,
            origin_mode=OriginMode.BBOX_BOTTOM_LEFT,
            pad_hole_mode=PadHoleMode.SOLID,
        )
        geom = extract_board_geometry(self.board, settings)

        self.assertAlmostEqual(geom.board_width, 50.0, places=4)
        self.assertAlmostEqual(geom.board_height, 30.0, places=4)
        self.assertEqual(len(geom.board_outlines), 1)
        self.assertEqual(len(geom.internal_cutouts), 1)

        # Expect exactly 2 copper regions:
        # 1) The GND zone (1 outer rectangle + 1 healed inner clearance hole around SIG1)
        # 2) The unified SIG1 trace+arc+pad1+pad2 island (1 outer contour, 0 holes in SOLID mode)
        self.assertEqual(len(geom.copper_regions), 2)

        hole_counts = sorted(len(r.holes) for r in geom.copper_regions)
        self.assertEqual(
            hole_counts,
            [0, 1],
            "SIG1 should be solid (0 holes) and GND zone should have 1 healed inner hole (no keyhole slit)",
        )

        # Every exported contour must pass VCarve Vector Validator rules & stay inside [0..50] x [0..30]
        for reg in geom.copper_regions:
            self.assertGreater(signed_ring_area(reg.outer), 0.0, "Outer ring must be CCW")
            assert_ring_passes_vector_validator(self, reg.outer)
            for hole in reg.holes:
                self.assertLess(signed_ring_area(hole), 0.0, "Inner hole ring must be CW")
                assert_ring_passes_vector_validator(self, hole)

        for outline in geom.board_outlines:
            assert_ring_passes_vector_validator(self, outline)
            xs = [p[0] for p in outline]
            ys = [p[1] for p in outline]
            self.assertAlmostEqual(min(xs), 0.0, places=4)
            self.assertAlmostEqual(min(ys), 0.0, places=4)
            self.assertAlmostEqual(max(xs), 50.0, places=4)
            self.assertAlmostEqual(max(ys), 30.0, places=4)

        for slot in geom.internal_cutouts:
            assert_ring_passes_vector_validator(self, slot)

    def test_pilot_hole_mode_punches_center_holes_even_under_track_endpoints(self) -> None:
        settings = ExportSettings(
            copper_layer="B.Cu",
            mirror_x=True,
            pad_hole_mode=PadHoleMode.PILOT,
            pilot_hole_diameter_mm=0.40,
        )
        geom = extract_board_geometry(self.board, settings)
        hole_counts = sorted(len(r.holes) for r in geom.copper_regions)
        # GND zone still has 1 clearance hole; SIG1 island now has 2 pilot holes (pad1 & pad2)
        self.assertEqual(hole_counts, [1, 2])

    def test_dxf_export_structure_and_action_plugin_metadata(self) -> None:
        plugin = KiCadToVCarvePlugin()
        plugin.defaults()
        self.assertTrue(plugin.name)
        self.assertTrue(Path(plugin.icon_file_name).is_file())

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dxf = Path(tmpdir) / "test_vcarve.dxf"
            settings = ExportSettings(output_path=out_dxf)
            saved_path, geom = run_headless_export(self.board, settings)
            self.assertEqual(saved_path, out_dxf)
            self.assertTrue(saved_path.is_file())

            text = saved_path.read_text(encoding="ascii")
            raw_lines = [ln.strip() for ln in text.splitlines()]
            self.assertEqual(len(raw_lines) % 2, 0, "DXF must consist of code/value pairs")

            pairs = [
                (int(raw_lines[i]), raw_lines[i + 1])
                for i in range(0, len(raw_lines), 2)
            ]

            # Validate AC1015 version, $INSUNITS = 4 (mm), balanced sections, and unique handles
            self.assertIn((1, "AC1015"), pairs)
            ins_idx = pairs.index((9, "$INSUNITS"))
            self.assertEqual(pairs[ins_idx + 1], (70, "4"))

            sections_open = sum(1 for p in pairs if p == (0, "SECTION"))
            sections_close = sum(1 for p in pairs if p == (0, "ENDSEC"))
            self.assertEqual(sections_open, 5)
            self.assertEqual(sections_open, sections_close)
            self.assertEqual(pairs[-1], (0, "EOF"))

            # Every handle (code 5 and 105) except HEADER $HANDSEED must be unique
            header_end = pairs.index((0, "ENDSEC"))
            handles = [
                val for code, val in pairs[header_end:] if code in (5, 105)
            ]
            self.assertEqual(
                len(handles),
                len(set(handles)),
                "Duplicate DXF entity/table handles detected!",
            )

            # Verify expected semantic VCarve layers and closed LWPOLYLINE flags
            self.assertIn((8, LayerNames.COPPER_TRACES), pairs)
            self.assertIn((8, LayerNames.BOARD_OUTLINE), pairs)
            self.assertIn((8, LayerNames.MILL_SLOTS), pairs)

            lwpoly_count = sum(1 for p in pairs if p == (0, "LWPOLYLINE"))
            expected_polys = (
                len(flatten_copper_contours(geom.copper_regions))
                + len(geom.board_outlines)
                + len(geom.internal_cutouts)
            )
            self.assertEqual(lwpoly_count, expected_polys)


if __name__ == "__main__":
    unittest.main(verbosity=2)
