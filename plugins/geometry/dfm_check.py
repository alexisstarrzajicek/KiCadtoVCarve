"""Pre-Export CNC Manufacturability (DFM) Clearance & Slot-Width Checker.

Detects two classes of CNC milling issues relative to the user's target cutting
tool diameter (default 0.80 mm):
1. Copper net-to-net clearance gaps narrower than tool_diameter_mm, where
   Vectric VCarve's Outside Profile / Pocket toolpath cannot fit between traces
   or pads and would leave uncut copper bridges (short circuits).
2. Internal MILL_SLOTS (oblong pad slots or internal Edge.Cuts cutouts) narrower
   than tool_diameter_mm, where the endmill cannot enter the slot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

from ..config import ExportSettings, Units
from .coords import (
    CoordinateTransformer,
    NM_PER_MM,
    Point2D,
    extract_aux_origin_nm,
    extract_board_bbox_nm,
    mm_to_nm,
)
from .copper_union import resolve_copper_layer_id
from .extractor import pad_has_through_hole


@dataclass(frozen=True)
class ClearanceViolation:
    """A pair of distinct copper nets/islands closer than tool_diameter_mm."""

    net_a: str
    net_b: str
    gap_mm: float
    location_vcarve: Point2D
    location_kicad_mm: Point2D


@dataclass(frozen=True)
class SlotWidthViolation:
    """An internal routed slot (pad or Edge.Cuts) narrower than tool_diameter_mm."""

    description: str
    estimated_width_mm: float
    location_vcarve: Point2D
    location_kicad_mm: Point2D


@dataclass
class DfmReport:
    """Result of running pre-export CNC manufacturability checks on a PCB."""

    tool_diameter_mm: float
    copper_layer: str
    tool_label: str = ""
    min_copper_gap_mm: float | None = None
    checked_group_count: int = 0
    clearance_violations: list[ClearanceViolation] = field(default_factory=list)
    slot_violations: list[SlotWidthViolation] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.clearance_violations and not self.slot_violations

    @property
    def total_violations(self) -> int:
        return len(self.clearance_violations) + len(self.slot_violations)

    def format_summary(
        self,
        units: Units = Units.MM,
        max_items: int = 8,
    ) -> str:
        """Render a concise human-readable DFM summary for dialogs and warnings."""
        unit_lbl = units.value
        bit_desc = self.tool_label or f"{self.tool_diameter_mm:.2f} mm"
        width_fmt = (
            f"{self.tool_diameter_mm:.3f}"
            if round(self.tool_diameter_mm, 2) != round(self.tool_diameter_mm, 3)
            else f"{self.tool_diameter_mm:.2f}"
        )
        header = (
            f"Target Milling Bit: {bit_desc}   |   "
            f"Copper Layer: {self.copper_layer}"
        )

        if self.min_copper_gap_mm is not None:
            gap_line = f"Minimum Detected Net-to-Net Gap: {self.min_copper_gap_mm:.3f} mm"
        elif self.checked_group_count <= 1:
            gap_line = "Minimum Detected Net-to-Net Gap: N/A (< 2 distinct copper nets)"
        else:
            gap_line = "Minimum Detected Net-to-Net Gap: > 10.0 mm (well clear)"

        if self.passed:
            return (
                f"DFM CHECK PASSED\n"
                f"{header}\n"
                f"{gap_line}\n\n"
                f"All distinct copper nets and internal slots can be cleanly milled "
                f"with an effective cut width of {width_fmt} mm."
            )

        lines: list[str] = [
            f"DFM WARNING: {self.total_violations} feature(s) tighter than "
            f"{width_fmt} mm effective cut width!",
            header,
            gap_line,
        ]

        if self.clearance_violations:
            lines.append("")
            lines.append(
                f"Copper Clearance Warnings ({len(self.clearance_violations)} net pair(s) "
                f"< {width_fmt} mm — risk of uncut copper short):"
            )
            for v in self.clearance_violations[:max_items]:
                vx, vy = v.location_vcarve
                kx, ky = v.location_kicad_mm
                lines.append(
                    f"  • {v.gap_mm:.3f} mm gap between [{v.net_a}] and [{v.net_b}] "
                    f"at VCarve ({vx:.2f}, {vy:.2f} {unit_lbl}) / KiCad ({kx:.2f}, {ky:.2f} mm)"
                )
            extra_cu = len(self.clearance_violations) - max_items
            if extra_cu > 0:
                lines.append(f"  ... and {extra_cu} more copper clearance warning(s).")

        if self.slot_violations:
            lines.append("")
            lines.append(
                f"Narrow Slot Warnings ({len(self.slot_violations)} slot(s) "
                f"< {width_fmt} mm effective cut width):"
            )
            for sv in self.slot_violations[:max_items]:
                vx, vy = sv.location_vcarve
                kx, ky = sv.location_kicad_mm
                lines.append(
                    f"  • {sv.estimated_width_mm:.2f} mm wide: {sv.description} "
                    f"at VCarve ({vx:.2f}, {vy:.2f} {unit_lbl}) / KiCad ({kx:.2f}, {ky:.2f} mm)"
                )
            extra_sl = len(self.slot_violations) - max_items
            if extra_sl > 0:
                lines.append(f"  ... and {extra_sl} more narrow slot warning(s).")

        return "\n".join(lines)


@dataclass
class _CopperElectricalGroup:
    """Internal representation of one electrically distinct copper polygon set."""

    label: str
    net_code: int
    is_unconnected_island: bool
    poly_set: object
    min_x_nm: int
    min_y_nm: int
    max_x_nm: int
    max_y_nm: int


def _item_net_code_and_name(item: object) -> tuple[int, str]:
    """Read (net_code, net_name) from a BOARD_CONNECTED_ITEM, or (0, '') for graphics."""
    if hasattr(item, "GetNetCode"):
        code = int(item.GetNetCode())  # type: ignore[attr-defined]
        if code > 0:
            name = ""
            if hasattr(item, "GetShortNetname"):
                name = str(item.GetShortNetname() or "").strip()  # type: ignore[attr-defined]
            if not name and hasattr(item, "GetNetname"):
                name = str(item.GetNetname() or "").strip()  # type: ignore[attr-defined]
            return code, (name or f"Net#{code}")
    return 0, ""


def _build_electrical_groups(
    board: object,
    layer_id: int,
    max_err_nm: int,
) -> list[_CopperElectricalGroup]:
    """Group copper on layer_id into simplified SHAPE_POLY_SETs per electrical net."""
    import pcbnew

    net_polys: dict[int, object] = {}
    net_names: dict[int, str] = {}
    unconnected_ps = pcbnew.SHAPE_POLY_SET()

    def target_ps_for(item: object) -> object:
        code, name = _item_net_code_and_name(item)
        if code > 0:
            if code not in net_polys:
                net_polys[code] = pcbnew.SHAPE_POLY_SET()
                net_names[code] = name
            return net_polys[code]
        return unconnected_ps

    # 1. Tracks, Arcs, and Vias
    for track in board.GetTracks():  # type: ignore[attr-defined]
        if track.IsOnLayer(layer_id):
            track.TransformShapeToPolygon(
                target_ps_for(track), layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
            )

    # 2. Footprint Pads, Copper Graphics, and Footprint Zones
    for fp in board.GetFootprints():  # type: ignore[attr-defined]
        for pad in fp.Pads():
            if pad.IsOnLayer(layer_id):
                pad.TransformShapeToPolygon(
                    target_ps_for(pad), layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
                )
        for gitem in fp.GraphicalItems():
            if gitem.IsOnLayer(layer_id):
                gitem.TransformShapeToPolygon(
                    target_ps_for(gitem), layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
                )
        if hasattr(fp, "Zones"):
            for fzone in fp.Zones():
                if not fzone.GetIsRuleArea() and fzone.IsOnLayer(layer_id):
                    if not fzone.IsFilled():
                        filler = pcbnew.ZONE_FILLER(board)
                        zv = pcbnew.ZONES()
                        zv.append(fzone)
                        filler.Fill(zv)
                    fzone.TransformShapeToPolygon(
                        target_ps_for(fzone), layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
                    )

    # 3. Board-level Copper Graphics / Text
    for drawing in board.GetDrawings():  # type: ignore[attr-defined]
        if drawing.IsOnLayer(layer_id):
            drawing.TransformShapeToPolygon(
                target_ps_for(drawing), layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
            )

    # 4. Board Copper Zones
    for zone in board.Zones():  # type: ignore[attr-defined]
        if not zone.GetIsRuleArea() and zone.IsOnLayer(layer_id):
            if not zone.IsFilled():
                filler = pcbnew.ZONE_FILLER(board)
                zv = pcbnew.ZONES()
                zv.append(zone)
                filler.Fill(zv)
            zone.TransformShapeToPolygon(
                target_ps_for(zone), layer_id, 0, max_err_nm, pcbnew.ERROR_OUTSIDE
            )

    groups: list[_CopperElectricalGroup] = []

    for code in sorted(net_polys.keys()):
        ps = net_polys[code]
        if ps.OutlineCount() == 0:
            continue
        ps.Simplify()
        ps.NormalizeAreaOutlines()
        if ps.OutlineCount() == 0:
            continue
        bb = ps.BBox()
        groups.append(
            _CopperElectricalGroup(
                label=net_names[code],
                net_code=code,
                is_unconnected_island=False,
                poly_set=ps,
                min_x_nm=int(bb.GetLeft()),
                min_y_nm=int(bb.GetTop()),
                max_x_nm=int(bb.GetRight()),
                max_y_nm=int(bb.GetBottom()),
            )
        )

    # Split unconnected (net == 0) copper into disjoint connected islands so un-netted
    # pads/traces on freehand or partially routed boards are still checked against neighbors!
    if unconnected_ps.OutlineCount() > 0:
        unconnected_ps.Simplify()
        unconnected_ps.NormalizeAreaOutlines()
        for idx in range(int(unconnected_ps.OutlineCount())):
            island_ps = pcbnew.SHAPE_POLY_SET()
            outer_chain = unconnected_ps.Outline(idx)
            island_ps.NewOutline()
            for pt_i in range(int(outer_chain.PointCount())):
                pt = outer_chain.CPoint(pt_i)
                island_ps.Append(int(pt.x), int(pt.y))

            for h_i in range(int(unconnected_ps.HoleCount(idx))):
                hole_ps = pcbnew.SHAPE_POLY_SET()
                hole_chain = unconnected_ps.Hole(idx, h_i)
                hole_ps.NewOutline()
                for pt_i in range(int(hole_chain.PointCount())):
                    pt = hole_chain.CPoint(pt_i)
                    hole_ps.Append(int(pt.x), int(pt.y))
                island_ps.BooleanSubtract(hole_ps)

            bb = island_ps.BBox()
            groups.append(
                _CopperElectricalGroup(
                    label=f"<unconnected #{idx + 1}>",
                    net_code=0,
                    is_unconnected_island=True,
                    poly_set=island_ps,
                    min_x_nm=int(bb.GetLeft()),
                    min_y_nm=int(bb.GetTop()),
                    max_x_nm=int(bb.GetRight()),
                    max_y_nm=int(bb.GetBottom()),
                )
            )

    return groups


def _estimate_polygon_slot_width_mm(
    slot_poly: object,
    tool_diameter_mm: float,
    max_err_nm: int,
) -> float | None:
    """Return estimated slot width in mm if narrower than tool_diameter_mm, else None."""
    import pcbnew

    # Erode by slightly less than tool radius (0.5 um margin avoids floating-point boundary noise)
    check_radius_nm = max(1_000, mm_to_nm(tool_diameter_mm * 0.5) - 500)
    eroded = pcbnew.SHAPE_POLY_SET(slot_poly)
    eroded.Inflate(
        -check_radius_nm,
        pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS,
        max_err_nm,
        True,
    )
    if eroded.OutlineCount() > 0:
        return None

    # Binary-search the maximum inscribed radius to report an accurate slot width
    lo_nm = 0
    hi_nm = check_radius_nm
    for _ in range(9):
        mid_nm = (lo_nm + hi_nm) // 2
        probe = pcbnew.SHAPE_POLY_SET(slot_poly)
        probe.Inflate(
            -mid_nm,
            pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS,
            max_err_nm,
            True,
        )
        if probe.OutlineCount() > 0:
            lo_nm = mid_nm
        else:
            hi_nm = mid_nm

    return round((lo_nm + hi_nm) / float(NM_PER_MM), 3)


def run_dfm_check(
    board: object,
    settings: ExportSettings,
) -> DfmReport:
    """Analyze copper net clearances and internal slot widths against settings.effective_tool_diameter_mm."""
    import pcbnew

    tool_dia_mm = float(settings.effective_tool_diameter_mm)
    # Subtract 0.5 micron epsilon so exact boundary values (e.g. 0.800 mm gap vs 0.80 mm bit) pass
    tool_dia_nm = max(1_000, mm_to_nm(tool_dia_mm) - 500)
    # Search window slightly wider than tool diameter so we also report passing minimum gap nearby
    probe_margin_nm = max(tool_dia_nm, mm_to_nm(max(tool_dia_mm * 3.0, 3.0)))
    max_err_nm = max(1_000, mm_to_nm(settings.arc_tolerance_mm))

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

    layer_id = resolve_copper_layer_id(board, settings.copper_layer)
    groups = _build_electrical_groups(board, layer_id, max_err_nm)

    clearance_violations: list[ClearanceViolation] = []
    min_gap_nm: float | None = None

    pt_a = pcbnew.VECTOR2I()
    pt_b = pcbnew.VECTOR2I()

    n_groups = len(groups)
    for i in range(n_groups):
        ga = groups[i]
        for j in range(i + 1, n_groups):
            gb = groups[j]

            # Fast axis-aligned bounding-box cull
            if (
                ga.max_x_nm + probe_margin_nm < gb.min_x_nm
                or gb.max_x_nm + probe_margin_nm < ga.min_x_nm
                or ga.max_y_nm + probe_margin_nm < gb.min_y_nm
                or gb.max_y_nm + probe_margin_nm < ga.min_y_nm
            ):
                continue

            if not ga.poly_set.NearestPoints(gb.poly_set, pt_a, pt_b):  # type: ignore[attr-defined]
                continue

            dist_nm = math.hypot(int(pt_b.x) - int(pt_a.x), int(pt_b.y) - int(pt_a.y))

            # If an unconnected copper graphic/track physically touches a netted pad (dist == 0),
            # treat it as intentionally joined rather than a net-to-net gap violation.
            if (ga.is_unconnected_island or gb.is_unconnected_island) and dist_nm < 500.0:
                continue

            if min_gap_nm is None or dist_nm < min_gap_nm:
                min_gap_nm = dist_nm

            if dist_nm < tool_dia_nm:
                mid_x_nm = (int(pt_a.x) + int(pt_b.x)) * 0.5
                mid_y_nm = (int(pt_a.y) + int(pt_b.y)) * 0.5
                clearance_violations.append(
                    ClearanceViolation(
                        net_a=ga.label,
                        net_b=gb.label,
                        gap_mm=round(dist_nm / float(NM_PER_MM), 4),
                        location_vcarve=transformer.to_vcarve(mid_x_nm, mid_y_nm),
                        location_kicad_mm=(
                            round(mid_x_nm / float(NM_PER_MM), 3),
                            round(mid_y_nm / float(NM_PER_MM), 3),
                        ),
                    )
                )

    clearance_violations.sort(key=lambda v: (v.gap_mm, v.net_a, v.net_b))

    # Check internal MILL_SLOTS (oblong pad slots + internal Edge.Cuts cutouts)
    slot_violations: list[SlotWidthViolation] = []

    if settings.export_drills:
        for fp in board.GetFootprints():  # type: ignore[attr-defined]
            fp_ref = str(fp.GetReference() or "").strip() or "Footprint"
            for pad in fp.Pads():
                if not pad_has_through_hole(pad):
                    continue
                if pad.GetDrillShape() != pcbnew.PAD_DRILL_SHAPE_OBLONG:
                    continue
                dsz = pad.GetDrillSize()
                dx_nm, dy_nm = int(dsz.x), int(dsz.y)
                if dx_nm == dy_nm:
                    continue
                minor_nm = min(dx_nm, dy_nm)
                if minor_nm < tool_dia_nm:
                    pos = pad.GetPosition()
                    px_nm, py_nm = int(pos.x), int(pos.y)
                    pad_num = str(pad.GetNumber() or "?").strip()
                    slot_violations.append(
                        SlotWidthViolation(
                            description=f"{fp_ref} pad {pad_num} oblong slot",
                            estimated_width_mm=round(minor_nm / float(NM_PER_MM), 3),
                            location_vcarve=transformer.to_vcarve(px_nm, py_nm),
                            location_kicad_mm=(
                                round(px_nm / float(NM_PER_MM), 3),
                                round(py_nm / float(NM_PER_MM), 3),
                            ),
                        )
                    )

    if has_edge_outlines:
        for o_idx in range(int(edge_ps.OutlineCount())):
            for h_idx in range(int(edge_ps.HoleCount(o_idx))):
                h_chain = edge_ps.Hole(o_idx, h_idx)
                pts_nm = [
                    (int(h_chain.CPoint(k).x), int(h_chain.CPoint(k).y))
                    for k in range(int(h_chain.PointCount()))
                ]
                if h_chain.Area() < 0:
                    pts_nm.reverse()
                if len(pts_nm) < 3:
                    continue

                single_slot = pcbnew.SHAPE_POLY_SET()
                single_slot.NewOutline()
                for px_nm, py_nm in pts_nm:
                    single_slot.Append(px_nm, py_nm)

                est_w = _estimate_polygon_slot_width_mm(
                    single_slot, tool_dia_mm, max_err_nm
                )
                if est_w is not None:
                    bb = single_slot.BBox()
                    cx_nm = int(bb.GetCenter().x)
                    cy_nm = int(bb.GetCenter().y)
                    slot_violations.append(
                        SlotWidthViolation(
                            description="Internal Edge.Cuts cutout",
                            estimated_width_mm=est_w,
                            location_vcarve=transformer.to_vcarve(cx_nm, cy_nm),
                            location_kicad_mm=(
                                round(cx_nm / float(NM_PER_MM), 3),
                                round(cy_nm / float(NM_PER_MM), 3),
                            ),
                        )
                    )

    slot_violations.sort(key=lambda sv: sv.estimated_width_mm)

    return DfmReport(
        tool_diameter_mm=tool_dia_mm,
        copper_layer=settings.copper_layer,
        tool_label=settings.tool_description,
        min_copper_gap_mm=(
            round(min_gap_nm / float(NM_PER_MM), 4) if min_gap_nm is not None else None
        ),
        checked_group_count=n_groups,
        clearance_violations=clearance_violations,
        slot_violations=slot_violations,
    )
