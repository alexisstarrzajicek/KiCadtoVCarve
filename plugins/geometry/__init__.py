"""Geometry extraction, coordinate normalization, and boolean copper union modules."""

from .coords import (
    NM_PER_INCH,
    NM_PER_MM,
    BoundingBoxNM,
    CoordinateTransformer,
    Point2D,
    clean_closed_ring,
    extract_aux_origin_nm,
    extract_board_bbox_nm,
    mm_to_nm,
    nm_to_units,
    orient_ring,
    signed_ring_area,
)

from .dfm_check import (
    ClearanceViolation,
    DfmReport,
    SlotWidthViolation,
    run_dfm_check,
)
from .extractor import (
    DrillGroup,
    RawDrillHoleNM,
    build_pocket_boundary_polyset,
    cluster_drill_diameters_mm,
    extract_circular_drills_and_slot_polyset,
)

__all__ = [
    "NM_PER_INCH",
    "NM_PER_MM",
    "BoundingBoxNM",
    "ClearanceViolation",
    "CoordinateTransformer",
    "DfmReport",
    "DrillGroup",
    "Point2D",
    "RawDrillHoleNM",
    "SlotWidthViolation",
    "build_pocket_boundary_polyset",
    "clean_closed_ring",
    "cluster_drill_diameters_mm",
    "extract_aux_origin_nm",
    "extract_board_bbox_nm",
    "extract_circular_drills_and_slot_polyset",
    "mm_to_nm",
    "nm_to_units",
    "orient_ring",
    "run_dfm_check",
    "signed_ring_area",
]
