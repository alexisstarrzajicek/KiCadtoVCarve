"""Native SHAPE_POLY_SET Boolean Copper Union and Edge.Cuts Outline Extractor.

Converts overlapping KiCad copper primitives (tracks, arcs, vias, pads, filled
zones, and copper graphics/text) into watertight, non-overlapping closed 2D
polygons with distinct outer contours (CCW) and inner hole contours (CW).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

from ..config import ExportSettings, PadHoleMode
from .coords import (
    CoordinateTransformer,
    Point2D,
    extract_aux_origin_nm,
    extract_board_bbox_nm,
    mm_to_nm,
)
from .extractor import (
    DrillGroup,
    build_pocket_boundary_polyset,
    extract_circular_drills_and_slot_polyset,
    pad_has_through_hole,
)


@dataclass
class PolygonWithHoles:
    """A single watertight 2D region in VCarve coordinates (outer CCW, holes CW)."""

    outer: list[Point2D]
    holes: list[list[Point2D]] = field(default_factory=list)


@dataclass
class ExtractedBoardGeometry:
    """Normalized 2D vector geometry ready for DXF/SVG export."""

    copper_regions: list[PolygonWithHoles] = field(default_factory=list)
    pocket_boundaries: list[list[Point2D]] = field(default_factory=list)
    drill_groups: list[DrillGroup] = field(default_factory=list)
    board_outlines: list[list[Point2D]] = field(default_factory=list)
    internal_cutouts: list[list[Point2D]] = field(default_factory=list)
    alignment_hole_centers: list[Point2D] = field(default_factory=list)
    alignment_hole_diameter: float = 0.0
    laser_copper_regions: list[PolygonWithHoles] = field(default_factory=list)
    laser_board_outlines: list[list[Point2D]] = field(default_factory=list)
    laser_internal_cutouts: list[list[Point2D]] = field(default_factory=list)
    laser_drill_holes: list[tuple[Point2D, float]] = field(default_factory=list)
    laser_warnings: list[str] = field(default_factory=list)
    board_width: float = 0.0
    board_height: float = 0.0

    @property
    def total_drill_holes(self) -> int:
        """Total number of circular drill holes across all diameter groups."""
        return sum(len(group.centers) for group in self.drill_groups)


def resolve_copper_layer_id(board: object, layer_name: str) -> int:
    """Resolve a copper layer name such as 'F.Cu' or 'B.Cu' to a pcbnew layer ID."""
    import pcbnew

    if layer_name == "F.Cu":
        return int(pcbnew.F_Cu)
    if layer_name == "B.Cu":
        return int(pcbnew.B_Cu)

    layer_id = int(board.GetLayerID(layer_name))  # type: ignore[attr-defined]
    if layer_id < 0:
        raise ValueError(f"Unknown KiCad layer name: {layer_name!r}")
    return layer_id


def _chain_to_points_nm(chain: object) -> list[tuple[int, int]]:
    """Read raw (x_nm, y_nm) vertices from a pcbnew.SHAPE_LINE_CHAIN."""
    count = int(chain.PointCount())  # type: ignore[attr-defined]
    pts: list[tuple[int, int]] = []
    for idx in range(count):
        pt = chain.CPoint(idx)  # type: ignore[attr-defined]
        pts.append((int(pt.x), int(pt.y)))
    return pts


def _polyset_to_regions(
    poly_set: object,
    transformer: CoordinateTransformer,
) -> list[PolygonWithHoles]:
    """Convert a simplified SHAPE_POLY_SET into normalized PolygonWithHoles items."""
    regions: list[PolygonWithHoles] = []
    outline_count = int(poly_set.OutlineCount())  # type: ignore[attr-defined]

    for o_idx in range(outline_count):
        outer_nm = _chain_to_points_nm(poly_set.Outline(o_idx))  # type: ignore[attr-defined]
        outer_ring = transformer.transform_ring(outer_nm, ccw=True)
        if not outer_ring:
            continue

        holes: list[list[Point2D]] = []
        hole_count = int(poly_set.HoleCount(o_idx))  # type: ignore[attr-defined]
        for h_idx in range(hole_count):
            hole_nm = _chain_to_points_nm(poly_set.Hole(o_idx, h_idx))  # type: ignore[attr-defined]
            hole_ring = transformer.transform_ring(hole_nm, ccw=False)
            if hole_ring:
                holes.append(hole_ring)

        regions.append(PolygonWithHoles(outer=outer_ring, holes=holes))

    return regions


def _offset_polyset(poly_set: object, offset_nm: int, max_err_nm: int) -> object:
    """Return a simplified copy offset by ``offset_nm`` using KiCad's polygon engine."""
    import pcbnew

    offset = pcbnew.SHAPE_POLY_SET(poly_set)
    if int(offset.OutlineCount()) > 0 and offset_nm != 0:
        offset.Inflate(
            offset_nm,
            pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS,
            max_err_nm,
            True,
        )
        if int(offset.OutlineCount()) > 0:
            offset.Simplify()
            offset.NormalizeAreaOutlines()
    return offset


def _hole_count(poly_set: object) -> int:
    """Return the number of interior rings in a SHAPE_POLY_SET."""
    return sum(
        int(poly_set.HoleCount(idx))  # type: ignore[attr-defined]
        for idx in range(int(poly_set.OutlineCount()))  # type: ignore[attr-defined]
    )


def _append_circle_polygon(
    poly_set: object,
    center_x_nm: int,
    center_y_nm: int,
    radius_nm: int,
    max_err_nm: int,
) -> None:
    """Append an approximated circular polygon to a SHAPE_POLY_SET."""
    if radius_nm <= 0:
        return
    # Choose segment count so chord sagitta error <= max_err_nm
    ratio = max(0.0, 1.0 - (max_err_nm / float(radius_nm)))
    half_angle = math.acos(min(1.0, max(-1.0, ratio))) if ratio < 1.0 else 0.1
    seg_count = max(16, int(math.ceil(math.pi / max(half_angle, 1e-3))))

    poly_set.NewOutline()  # type: ignore[attr-defined]
    for i in range(seg_count):
        theta = (2.0 * math.pi * i) / seg_count
        px = int(round(center_x_nm + radius_nm * math.cos(theta)))
        py = int(round(center_y_nm + radius_nm * math.sin(theta)))
        poly_set.Append(px, py)  # type: ignore[attr-defined]


def _collect_zone_copper(
    zone: object,
    board: object,
    layer_id: int,
    target_poly_set: object,
    max_err_nm: int,
) -> None:
    """Extract filled copper polygons from a PCB zone, ignoring rule/keepout areas."""
    import pcbnew

    if zone.GetIsRuleArea():  # type: ignore[attr-defined]
        return
    if not zone.IsOnLayer(layer_id):  # type: ignore[attr-defined]
        return

    if not zone.IsFilled():  # type: ignore[attr-defined]
        filler = pcbnew.ZONE_FILLER(board)
        zones_vec = pcbnew.ZONES()
        zones_vec.append(zone)
        filler.Fill(zones_vec)

    zone.TransformShapeToPolygon(  # type: ignore[attr-defined]
        target_poly_set,
        layer_id,
        0,
        max_err_nm,
        pcbnew.ERROR_OUTSIDE,
    )


def build_copper_union_polyset(
    board: object,
    settings: ExportSettings,
) -> object:
    """Build a simplified, boolean-unioned SHAPE_POLY_SET for the selected copper layer."""
    import pcbnew

    layer_id = resolve_copper_layer_id(board, settings.copper_layer)
    max_err_nm = max(1_000, mm_to_nm(settings.arc_tolerance_mm))

    copper_ps = pcbnew.SHAPE_POLY_SET()
    hole_cutouts_ps = pcbnew.SHAPE_POLY_SET()

    # 1. Tracks, Arcs, and Vias
    for track in board.GetTracks():  # type: ignore[attr-defined]
        if track.IsOnLayer(layer_id):
            track.TransformShapeToPolygon(
                copper_ps, layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
            )

    # 2. Footprints: Pads, Footprint Copper Graphics/Text, and Footprint Zones
    pilot_radius_nm = max(0, mm_to_nm(settings.pilot_hole_diameter_mm * 0.5))
    for fp in board.GetFootprints():  # type: ignore[attr-defined]
        for pad in fp.Pads():
            if pad.IsOnLayer(layer_id):
                pad.TransformShapeToPolygon(
                    copper_ps, layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
                )

            if settings.pad_hole_mode is not PadHoleMode.SOLID and pad_has_through_hole(pad):
                if settings.pad_hole_mode is PadHoleMode.EXACT:
                    pad.TransformHoleToPolygon(
                        hole_cutouts_ps, 0, max_err_nm, pcbnew.ERROR_INSIDE
                    )
                elif settings.pad_hole_mode is PadHoleMode.PILOT and pilot_radius_nm > 0:
                    drill_sz = pad.GetDrillSize()
                    actual_r = min(int(drill_sz.x), int(drill_sz.y)) // 2
                    r_nm = min(pilot_radius_nm, actual_r)
                    pos = pad.GetPosition()
                    _append_circle_polygon(
                        hole_cutouts_ps, int(pos.x), int(pos.y), r_nm, max_err_nm
                    )

        for gitem in fp.GraphicalItems():
            if gitem.IsOnLayer(layer_id):
                gitem.TransformShapeToPolygon(
                    copper_ps, layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
                )

        if hasattr(fp, "Zones"):
            for fzone in fp.Zones():
                _collect_zone_copper(fzone, board, layer_id, copper_ps, max_err_nm)

    # 3. Board-level Copper Graphics and Copper Text
    for drawing in board.GetDrawings():  # type: ignore[attr-defined]
        if drawing.IsOnLayer(layer_id):
            drawing.TransformShapeToPolygon(
                copper_ps, layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
            )

    # 4. Board Copper Zones
    for zone in board.Zones():  # type: ignore[attr-defined]
        _collect_zone_copper(zone, board, layer_id, copper_ps, max_err_nm)

    # 5. Boolean Union all overlapping copper & heal any fractured zone keyholes
    if copper_ps.OutlineCount() > 0:
        copper_ps.Simplify()
        copper_ps.NormalizeAreaOutlines()

        if (
            settings.pad_hole_mode is not PadHoleMode.SOLID
            and hole_cutouts_ps.OutlineCount() > 0
        ):
            hole_cutouts_ps.Simplify()
            copper_ps.BooleanSubtract(hole_cutouts_ps)
            copper_ps.Simplify()
            copper_ps.NormalizeAreaOutlines()

    return copper_ps


def extract_board_geometry(
    board: object,
    settings: ExportSettings,
) -> ExtractedBoardGeometry:
    """Extract normalized copper regions and Edge.Cuts contours from a pcbnew.BOARD."""
    import pcbnew

    edge_ps = pcbnew.SHAPE_POLY_SET()
    has_edge_outlines = bool(
        board.GetBoardPolygonOutlines(edge_ps, True) and edge_ps.OutlineCount() > 0  # type: ignore[attr-defined]
    )

    bbox_nm = extract_board_bbox_nm(
        board, edge_outlines=edge_ps if has_edge_outlines else None
    )
    aux_nm = extract_aux_origin_nm(board)

    transformer = CoordinateTransformer(
        bbox=bbox_nm,
        origin_mode=settings.origin_mode,
        units=settings.units,
        mirror_x=settings.mirror_x,
        aux_origin_nm=aux_nm,
        fallback_aux_to_bbox=settings.fallback_aux_to_bbox,
    )

    copper_ps = build_copper_union_polyset(board, settings)
    copper_regions = _polyset_to_regions(copper_ps, transformer)

    # Extract circular through-hole drills (grouped by diameter) and oblong pad slots
    drill_groups, mill_slots_ps = extract_circular_drills_and_slot_polyset(
        board, settings, transformer
    )

    # Extract chained Edge.Cuts board perimeter(s) and internal routed slots/cutouts
    board_outlines: list[list[Point2D]] = []
    internal_cutouts: list[list[Point2D]] = []
    pocket_boundaries: list[list[Point2D]] = []

    if has_edge_outlines:
        outline_count = int(edge_ps.OutlineCount())
        for o_idx in range(outline_count):
            outer_nm = _chain_to_points_nm(edge_ps.Outline(o_idx))
            outer_ring = transformer.transform_ring(outer_nm, ccw=True)
            if outer_ring:
                board_outlines.append(outer_ring)

            hole_count = int(edge_ps.HoleCount(o_idx))
            for h_idx in range(hole_count):
                h_chain = edge_ps.Hole(o_idx, h_idx)
                pts_nm = _chain_to_points_nm(h_chain)
                if h_chain.Area() < 0:
                    pts_nm.reverse()
                if len(pts_nm) >= 3:
                    mill_slots_ps.NewOutline()
                    for px_nm, py_nm in pts_nm:
                        mill_slots_ps.Append(px_nm, py_nm)

        if settings.include_pocket_boundary:
            pocket_ps = build_pocket_boundary_polyset(
                edge_ps,
                offset_mm=settings.pocket_boundary_offset_mm,
                arc_tolerance_mm=settings.arc_tolerance_mm,
            )
            for reg in _polyset_to_regions(pocket_ps, transformer):
                pocket_boundaries.append(reg.outer)

    if mill_slots_ps.OutlineCount() > 0:
        mill_slots_ps.Simplify()
        mill_slots_ps.NormalizeAreaOutlines()
        for slot_reg in _polyset_to_regions(mill_slots_ps, transformer):
            internal_cutouts.append(slot_reg.outer)
            internal_cutouts.extend(slot_reg.holes)

    result = ExtractedBoardGeometry(
        copper_regions=copper_regions,
        pocket_boundaries=pocket_boundaries,
        drill_groups=drill_groups,
        board_outlines=board_outlines,
        internal_cutouts=internal_cutouts,
        board_width=transformer.length_to_vcarve(bbox_nm.width_nm),
        board_height=transformer.length_to_vcarve(bbox_nm.height_nm),
    )

    if settings.generate_alignment_holes:
        diameter_mm = settings.alignment_hole_diameter_mm
        edge_offset_mm = settings.alignment_hole_edge_offset_mm
        spacing_mm = settings.alignment_hole_spacing_mm
        if (
            not all(math.isfinite(value) for value in (diameter_mm, edge_offset_mm, spacing_mm))
            or diameter_mm <= 0.0
            or edge_offset_mm <= diameter_mm * 0.5
            or spacing_mm <= diameter_mm
        ):
            raise ValueError(
                "Registration-hole diameter, edge offset, and spacing must be positive; "
                "the offset must clear the hole radius and spacing must exceed the diameter."
            )
        if not board_outlines:
            raise ValueError(
                "Registration holes require a valid closed Edge.Cuts board outline."
            )

        x_values = [point[0] for ring in board_outlines for point in ring]
        y_values = [point[1] for ring in board_outlines for point in ring]
        x_center = (min(x_values) + max(x_values)) * 0.5
        bottom_y = min(y_values)
        half_spacing = transformer.length_to_vcarve(mm_to_nm(spacing_mm * 0.5))
        offset_units = transformer.length_to_vcarve(mm_to_nm(edge_offset_mm))
        result.alignment_hole_centers = [
            (x_center - half_spacing, bottom_y - offset_units),
            (x_center + half_spacing, bottom_y - offset_units),
        ]
        result.alignment_hole_diameter = transformer.length_to_vcarve(
            mm_to_nm(diameter_mm)
        )

    if settings.generate_laser_layers:
        kerf_mm = settings.laser_kerf_mm
        if not math.isfinite(kerf_mm) or kerf_mm <= 0.0:
            raise ValueError("Laser kerf must be a finite value greater than 0 mm.")

        half_kerf_nm = mm_to_nm(kerf_mm * 0.5)
        max_err_nm = max(1_000, mm_to_nm(settings.arc_tolerance_mm))

        laser_copper_ps = _offset_polyset(copper_ps, half_kerf_nm, max_err_nm)
        result.laser_copper_regions = _polyset_to_regions(laser_copper_ps, transformer)
        if (
            laser_copper_ps.OutlineCount() < copper_ps.OutlineCount()
            or _hole_count(laser_copper_ps) < _hole_count(copper_ps)
        ):
            result.laser_warnings.append(
                "Laser kerf compensation joins copper regions or closes copper gaps; "
                "verify the resulting trace clearances."
            )

        outer_edge_ps = pcbnew.SHAPE_POLY_SET()
        for idx in range(int(edge_ps.OutlineCount())):
            outer_edge_ps.AddOutline(edge_ps.COutline(idx))
        laser_outer_ps = _offset_polyset(outer_edge_ps, half_kerf_nm, max_err_nm)
        result.laser_board_outlines = [
            region.outer for region in _polyset_to_regions(laser_outer_ps, transformer)
        ]
        if outer_edge_ps.OutlineCount() and not result.laser_board_outlines:
            result.laser_warnings.append(
                "The board perimeter collapsed during laser kerf compensation; "
                "no LASER_BOARD_CUT vectors were generated."
            )

        slot_outline_count = int(mill_slots_ps.OutlineCount())
        laser_slots_ps = _offset_polyset(mill_slots_ps, -half_kerf_nm, max_err_nm)
        result.laser_internal_cutouts = [
            ring
            for region in _polyset_to_regions(laser_slots_ps, transformer)
            for ring in (region.outer, *region.holes)
        ]
        if int(laser_slots_ps.OutlineCount()) < slot_outline_count:
            result.laser_warnings.append(
                "One or more internal slots or cutouts are narrower than the laser kerf "
                "and collapse after compensation."
            )

        kerf_drill_count = 0
        for group in drill_groups:
            compensated_diameter_mm = group.diameter_mm - kerf_mm
            if compensated_diameter_mm <= 0.0:
                kerf_drill_count += len(group.centers)
                continue
            compensated_diameter_units = transformer.length_to_vcarve(
                mm_to_nm(compensated_diameter_mm)
            )
            result.laser_drill_holes.extend(
                (center, compensated_diameter_units) for center in group.centers
            )
        if kerf_drill_count:
            result.laser_warnings.append(
                f"{kerf_drill_count} drill hole(s) are no larger than the {kerf_mm:.3f} mm "
                "laser kerf and cannot be compensated; omitted from LASER_DRILLS."
            )

    return result


def flatten_copper_contours(
    regions: Sequence[PolygonWithHoles],
) -> list[list[Point2D]]:
    """Return all outer and inner hole loops as closed non-overlapping contours."""
    loops: list[list[Point2D]] = []
    for region in regions:
        loops.append(region.outer)
        loops.extend(region.holes)
    return loops
