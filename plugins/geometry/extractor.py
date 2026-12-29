"""Through-hole drill, oblong pad slot, and copper pocket boundary extraction.

Implements Phase 2 geometry operations:
- Extracts PTH and NPTH pad drills, mounting holes, and optional via drills.
- Separates circular drills (exported as true DXF CIRCLEs grouped by diameter)
  from oblong/oval slot drills (exported as closed stadium polylines on MILL_SLOTS).
- Supports optional drill diameter snap/merge tolerance (snapping each cluster to
  its largest diameter so component leads still fit cleanly).
- Generates optional COPPER_POCKET_BOUNDARY contours offset from Edge.Cuts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from ..config import ExportSettings, LayerNames, Units
from .coords import CoordinateTransformer, NM_PER_MM, Point2D, mm_to_nm


@dataclass(frozen=True)
class RawDrillHoleNM:
    """Single circular drill hole in KiCad internal nanometers before grouping."""

    x_nm: int
    y_nm: int
    diameter_nm: int
    is_npth: bool = False
    is_via: bool = False


@dataclass
class DrillGroup:
    """Grouped circular drill holes sharing a target bit diameter and DXF layer."""

    diameter_mm: float
    diameter_units: float
    layer_name: str
    centers: list[Point2D] = field(default_factory=list)
    merged_from_mm: list[float] = field(default_factory=list)


def cluster_drill_diameters_mm(
    diameters_mm: Sequence[float],
    merge_tolerance_mm: float = 0.0,
) -> dict[float, float]:
    """Map each distinct rounded drill diameter (mm) to its target group diameter (mm).

    When merge_tolerance_mm > 0, sorted diameters whose span from the start of a
    cluster is <= merge_tolerance_mm are merged together and assigned the LARGEST
    diameter in that cluster so larger component pins are never undersized.
    """
    unique_sorted = sorted({round(d, 4) for d in diameters_mm if d > 0.0})
    if not unique_sorted:
        return {}

    tol = max(0.0, float(merge_tolerance_mm))
    if tol <= 0.0:
        return {d: d for d in unique_sorted}

    clusters: list[list[float]] = []
    current_cluster: list[float] = [unique_sorted[0]]

    for dia in unique_sorted[1:]:
        # Keep cluster span bounded by tol so sizes don't chain-drift indefinitely
        if (dia - current_cluster[0]) <= (tol + 1e-9):
            current_cluster.append(dia)
        else:
            clusters.append(current_cluster)
            current_cluster = [dia]
    clusters.append(current_cluster)

    mapping: dict[float, float] = {}
    for cluster in clusters:
        target_dia = max(cluster)
        for member in cluster:
            mapping[member] = target_dia
    return mapping


def pad_has_through_hole(pad: object) -> bool:
    """Return True if a PAD has either a circular drill hole or an oblong routed slot.

    Note: In KiCad 10, PAD.HasDrilledHole() returns False for oblong/oval slots,
    whereas PAD.HasHole() returns True for both circular drills and oblong slots.
    """
    if hasattr(pad, "HasHole"):
        return bool(pad.HasHole())  # type: ignore[attr-defined]

    import pcbnew

    if pad.GetAttribute() not in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH):  # type: ignore[attr-defined]
        return False
    sz = pad.GetDrillSize()  # type: ignore[attr-defined]
    return int(sz.x) > 0 and int(sz.y) > 0


def extract_circular_drills_and_slot_polyset(
    board: object,
    settings: ExportSettings,
    transformer: CoordinateTransformer,
) -> tuple[list[DrillGroup], object]:
    """Extract grouped circular drills and a SHAPE_POLY_SET of oblong pad slot holes."""
    import pcbnew

    max_err_nm = max(1_000, mm_to_nm(settings.arc_tolerance_mm))
    slot_ps = pcbnew.SHAPE_POLY_SET()

    if not settings.export_drills:
        return [], slot_ps

    raw_circles: list[RawDrillHoleNM] = []
    seen_nm: set[tuple[int, int, int]] = set()

    # 1. Footprint PTH and NPTH Pads (including mounting holes and oblong slots)
    for fp in board.GetFootprints():  # type: ignore[attr-defined]
        for pad in fp.Pads():
            if not pad_has_through_hole(pad):
                continue

            drill_sz = pad.GetDrillSize()
            dx_nm = int(drill_sz.x)
            dy_nm = int(drill_sz.y)
            if dx_nm <= 0 or dy_nm <= 0:
                continue

            is_oblong = (
                pad.GetDrillShape() == pcbnew.PAD_DRILL_SHAPE_OBLONG
                and dx_nm != dy_nm
            )
            if is_oblong:
                pad.TransformHoleToPolygon(
                    slot_ps, 0, max_err_nm, pcbnew.ERROR_INSIDE
                )
                continue

            pos = pad.GetPosition()
            key = (int(pos.x), int(pos.y), dx_nm)
            if key in seen_nm:
                continue
            seen_nm.add(key)

            is_npth = pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH
            raw_circles.append(
                RawDrillHoleNM(
                    x_nm=int(pos.x),
                    y_nm=int(pos.y),
                    diameter_nm=dx_nm,
                    is_npth=is_npth,
                    is_via=False,
                )
            )

    # 2. Optional Via Drills (useful on single-sided boards for wire jumper links)
    if settings.include_via_drills:
        for item in board.GetTracks():  # type: ignore[attr-defined]
            if isinstance(item, pcbnew.PCB_VIA):
                via_dia_nm = int(item.GetDrillValue())
                if via_dia_nm <= 0:
                    continue
                pos = item.GetPosition()
                key = (int(pos.x), int(pos.y), via_dia_nm)
                if key in seen_nm:
                    continue
                seen_nm.add(key)
                raw_circles.append(
                    RawDrillHoleNM(
                        x_nm=int(pos.x),
                        y_nm=int(pos.y),
                        diameter_nm=via_dia_nm,
                        is_npth=False,
                        is_via=True,
                    )
                )

    if slot_ps.OutlineCount() > 0:
        slot_ps.Simplify()
        slot_ps.NormalizeAreaOutlines()

    if not raw_circles:
        return [], slot_ps

    # 3. Group and optionally snap/merge circular drill sizes
    raw_dias_mm = [round(h.diameter_nm / float(NM_PER_MM), 4) for h in raw_circles]
    dia_map = cluster_drill_diameters_mm(
        raw_dias_mm,
        merge_tolerance_mm=settings.drill_merge_tolerance_mm,
    )

    grouped_centers: dict[float, list[Point2D]] = {}
    grouped_sources: dict[float, set[float]] = {}

    for hole, src_mm in zip(raw_circles, raw_dias_mm):
        target_mm = dia_map[src_mm]
        center_vc = transformer.to_vcarve(hole.x_nm, hole.y_nm)
        grouped_centers.setdefault(target_mm, []).append(center_vc)
        grouped_sources.setdefault(target_mm, set()).add(src_mm)

    drill_groups: list[DrillGroup] = []
    for target_mm in sorted(grouped_centers.keys()):
        target_nm = mm_to_nm(target_mm)
        dia_units = transformer.length_to_vcarve(target_nm)
        layer_name = LayerNames.drill_layer(target_mm, units=settings.units)
        # Sort centers deterministically (left-to-right, bottom-to-top) to minimize rapid travel
        sorted_centers = sorted(
            grouped_centers[target_mm],
            key=lambda pt: (round(pt[0], 4), round(pt[1], 4)),
        )
        drill_groups.append(
            DrillGroup(
                diameter_mm=target_mm,
                diameter_units=dia_units,
                layer_name=layer_name,
                centers=sorted_centers,
                merged_from_mm=sorted(grouped_sources[target_mm]),
            )
        )

    return drill_groups, slot_ps


def build_pocket_boundary_polyset(
    edge_outlines_ps: object,
    offset_mm: float,
    arc_tolerance_mm: float = 0.01,
) -> object:
    """Create an offset boundary SHAPE_POLY_SET from the outer Edge.Cuts perimeter."""
    import pcbnew

    outer_only = pcbnew.SHAPE_POLY_SET()
    outline_count = int(edge_outlines_ps.OutlineCount())  # type: ignore[attr-defined]
    for idx in range(outline_count):
        outer_only.AddOutline(edge_outlines_ps.COutline(idx))  # type: ignore[attr-defined]

    if outer_only.OutlineCount() == 0:
        return outer_only

    offset_nm = mm_to_nm(offset_mm)
    if offset_nm != 0:
        max_err_nm = max(1_000, mm_to_nm(arc_tolerance_mm))
        outer_only.Inflate(
            offset_nm,
            pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS,
            max_err_nm,
            True,
        )
        outer_only.Simplify()
        outer_only.NormalizeAreaOutlines()

    return outer_only
