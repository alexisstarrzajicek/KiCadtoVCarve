"""Coordinate conversion, horizontal mirroring, and CNC origin normalization.

KiCad uses integer nanometers with +X right and +Y down.
Vectric VCarve uses floating-point mm or inches with +X right and +Y up.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

from ..config import OriginMode, Units

NM_PER_MM: int = 1_000_000
NM_PER_INCH: int = 25_400_000

Point2D = tuple[float, float]


def mm_to_nm(value_mm: float) -> int:
    """Convert millimeters to integer nanometers."""
    return int(round(value_mm * NM_PER_MM))


def nm_to_units(value_nm: float, units: Units) -> float:
    """Convert nanometers to target output units (mm or inches)."""
    if units is Units.INCH:
        return value_nm / NM_PER_INCH
    return value_nm / NM_PER_MM


@dataclass(frozen=True)
class BoundingBoxNM:
    """Axis-aligned bounding box in KiCad internal nanometers (Y-down)."""

    min_x_nm: int
    min_y_nm: int
    max_x_nm: int
    max_y_nm: int

    @property
    def width_nm(self) -> int:
        return self.max_x_nm - self.min_x_nm

    @property
    def height_nm(self) -> int:
        return self.max_y_nm - self.min_y_nm

    @property
    def center_x_nm(self) -> float:
        return (self.min_x_nm + self.max_x_nm) * 0.5

    @property
    def center_y_nm(self) -> float:
        return (self.min_y_nm + self.max_y_nm) * 0.5

    @property
    def is_valid(self) -> bool:
        return self.width_nm > 0 and self.height_nm > 0


class CoordinateTransformer:
    """Transforms KiCad (x_nm, y_nm) coordinates into VCarve (x, y) work coordinates."""

    def __init__(
        self,
        bbox: BoundingBoxNM,
        origin_mode: OriginMode = OriginMode.BBOX_BOTTOM_LEFT,
        units: Units = Units.MM,
        mirror_x: bool = False,
        aux_origin_nm: tuple[int, int] = (0, 0),
        fallback_aux_to_bbox: bool = True,
    ) -> None:
        self.bbox = bbox
        self.origin_mode = origin_mode
        self.units = units
        self.mirror_x = mirror_x
        self.aux_origin_nm = aux_origin_nm
        self.fallback_aux_to_bbox = fallback_aux_to_bbox

        self.effective_origin_mode = self._resolve_effective_mode()

    def _resolve_effective_mode(self) -> OriginMode:
        if (
            self.origin_mode is OriginMode.KICAD_AUX_ORIGIN
            and self.fallback_aux_to_bbox
            and self.aux_origin_nm == (0, 0)
            and (self.bbox.min_x_nm != 0 or self.bbox.max_y_nm != 0)
        ):
            return OriginMode.BBOX_BOTTOM_LEFT
        return self.origin_mode

    def to_vcarve(self, x_nm: int | float, y_nm: int | float) -> Point2D:
        """Convert a single KiCad (x_nm, y_nm) point into VCarve (x, y) coordinates."""
        mode = self.effective_origin_mode

        if mode is OriginMode.BBOX_BOTTOM_LEFT:
            # After optional horizontal flip, keep the physical bottom-left at (0, 0).
            x_rel_nm = (
                (self.bbox.max_x_nm - x_nm)
                if self.mirror_x
                else (x_nm - self.bbox.min_x_nm)
            )
            y_rel_nm = self.bbox.max_y_nm - y_nm
        elif mode is OriginMode.BBOX_CENTER:
            cx = self.bbox.center_x_nm
            cy = self.bbox.center_y_nm
            x_rel_nm = (cx - x_nm) if self.mirror_x else (x_nm - cx)
            y_rel_nm = cy - y_nm
        elif mode is OriginMode.KICAD_AUX_ORIGIN:
            ax, ay = self.aux_origin_nm
            x_rel_nm = (ax - x_nm) if self.mirror_x else (x_nm - ax)
            y_rel_nm = ay - y_nm
        else:  # pragma: no cover
            raise ValueError(f"Unsupported origin mode: {mode}")

        return (nm_to_units(x_rel_nm, self.units), nm_to_units(y_rel_nm, self.units))

    def length_to_vcarve(self, length_nm: int | float) -> float:
        """Convert a scalar length/diameter from nanometers into target units."""
        return nm_to_units(length_nm, self.units)

    def transform_ring(
        self,
        points_nm: Iterable[tuple[int | float, int | float]],
        ccw: bool = True,
        min_segment_len: float = 1e-6,
    ) -> list[Point2D]:
        """Transform, deduplicate, and orient a closed polygon ring for VCarve."""
        transformed = [self.to_vcarve(x, y) for x, y in points_nm]
        cleaned = clean_closed_ring(transformed, min_segment_len=min_segment_len)
        if len(cleaned) < 3:
            return []
        return orient_ring(cleaned, ccw=ccw)


def signed_ring_area(points: Sequence[Point2D]) -> float:
    """Compute signed area via shoelace formula (> 0 for CCW, < 0 for CW in Y-up)."""
    n = len(points)
    if n < 3:
        return 0.0
    area2 = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        area2 += (x1 * y2) - (x2 * y1)
    return 0.5 * area2


def orient_ring(points: Sequence[Point2D], ccw: bool = True) -> list[Point2D]:
    """Ensure a closed ring has Counter-Clockwise (ccw=True) or Clockwise winding."""
    pts = list(points)
    area = signed_ring_area(pts)
    if (ccw and area < 0.0) or (not ccw and area > 0.0):
        pts.reverse()
    return pts


def clean_closed_ring(
    points: Sequence[Point2D],
    min_segment_len: float = 1e-6,
    collinear_sin_tol: float = 1e-7,
) -> list[Point2D]:
    """Remove duplicate consecutive vertices, closing duplicates, and collinear points.

    Eliminating zero-length spans prevents VCarve Vector Validator warnings when
    importing closed DXF LWPOLYLINE entities.
    """
    deduped: list[Point2D] = []
    min_sq = min_segment_len * min_segment_len

    for pt in points:
        if not deduped:
            deduped.append(pt)
            continue
        dx = pt[0] - deduped[-1][0]
        dy = pt[1] - deduped[-1][1]
        if (dx * dx + dy * dy) >= min_sq:
            deduped.append(pt)

    # Strip trailing vertex if it duplicates the start vertex (LWPOLYLINE closes implicitly)
    while len(deduped) > 1:
        dx = deduped[-1][0] - deduped[0][0]
        dy = deduped[-1][1] - deduped[0][1]
        if (dx * dx + dy * dy) < min_sq:
            deduped.pop()
        else:
            break

    if len(deduped) < 3:
        return []

    # Prune strictly collinear intermediate vertices
    simplified: list[Point2D] = []
    n = len(deduped)
    for i in range(n):
        prev_pt = deduped[(i - 1) % n]
        curr_pt = deduped[i]
        next_pt = deduped[(i + 1) % n]

        ux, uy = curr_pt[0] - prev_pt[0], curr_pt[1] - prev_pt[1]
        vx, vy = next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1]
        len_u = math.hypot(ux, uy)
        len_v = math.hypot(vx, vy)
        if len_u < min_segment_len or len_v < min_segment_len:
            continue

        cross_norm = abs(ux * vy - uy * vx) / (len_u * len_v)
        dot = ux * vx + uy * vy
        # Drop vertex only if segments continue in the exact same direction
        if cross_norm <= collinear_sin_tol and dot > 0.0:
            continue
        simplified.append(curr_pt)

    return simplified if len(simplified) >= 3 else []


def extract_board_bbox_nm(
    board: object,
    edge_outlines: object | None = None,
) -> BoundingBoxNM:
    """Extract exact Edge.Cuts centerline bounding box in nm from a pcbnew.BOARD.

    Prefers GetBoardPolygonOutlines().BBox() over GetBoardEdgesBoundingBox() so
    that Edge.Cuts graphical line stroke thickness (e.g. 0.10 mm) does not shift
    the CNC (0, 0) origin by half a stroke width.
    """
    import pcbnew

    poly_set = edge_outlines
    if poly_set is None:
        candidate = pcbnew.SHAPE_POLY_SET()
        if board.GetBoardPolygonOutlines(candidate, True) and candidate.OutlineCount() > 0:  # type: ignore[attr-defined]
            poly_set = candidate

    if poly_set is not None and int(poly_set.OutlineCount()) > 0:  # type: ignore[attr-defined]
        poly_bb = poly_set.BBox()  # type: ignore[attr-defined]
        if poly_bb.GetWidth() > 0 and poly_bb.GetHeight() > 0:
            return BoundingBoxNM(
                min_x_nm=int(poly_bb.GetLeft()),
                min_y_nm=int(poly_bb.GetTop()),
                max_x_nm=int(poly_bb.GetRight()),
                max_y_nm=int(poly_bb.GetBottom()),
            )

    edges_bb = board.GetBoardEdgesBoundingBox()  # type: ignore[attr-defined]
    if edges_bb.GetWidth() > 0 and edges_bb.GetHeight() > 0:
        return BoundingBoxNM(
            min_x_nm=int(edges_bb.GetLeft()),
            min_y_nm=int(edges_bb.GetTop()),
            max_x_nm=int(edges_bb.GetRight()),
            max_y_nm=int(edges_bb.GetBottom()),
        )

    full_bb = board.GetBoundingBox()  # type: ignore[attr-defined]
    if full_bb.GetWidth() > 0 and full_bb.GetHeight() > 0:
        return BoundingBoxNM(
            min_x_nm=int(full_bb.GetLeft()),
            min_y_nm=int(full_bb.GetTop()),
            max_x_nm=int(full_bb.GetRight()),
            max_y_nm=int(full_bb.GetBottom()),
        )

    raise ValueError(
        "Board has no geometry on Edge.Cuts or copper layers to determine bounding box."
    )


def extract_aux_origin_nm(board: object) -> tuple[int, int]:
    """Read KiCad's Drill/Place File (Aux) Origin in nanometers from DesignSettings."""
    ds = board.GetDesignSettings()  # type: ignore[attr-defined]
    aux = ds.GetAuxOrigin()
    return (int(aux.x), int(aux.y))
