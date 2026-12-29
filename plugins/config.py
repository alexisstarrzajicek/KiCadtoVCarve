"""Configuration models and locked-in defaults for KiCad -> VCarve export."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional


class Units(str, Enum):
    """Target output units for exported DXF/SVG files."""

    MM = "mm"
    INCH = "in"

    @property
    def dxf_insunits(self) -> int:
        """Return AutoCAD / VCarve $INSUNITS header code (4 = mm, 1 = inches)."""
        return 4 if self is Units.MM else 1


class OriginMode(str, Enum):
    """CNC X/Y work-coordinate origin reference point."""

    BBOX_BOTTOM_LEFT = "bbox_bottom_left"
    BBOX_CENTER = "bbox_center"
    KICAD_AUX_ORIGIN = "kicad_aux_origin"


class PadHoleMode(str, Enum):
    """How through-hole pad drills are represented on the copper trace layer."""

    SOLID = "solid_pads"
    PILOT = "pilot_holes"
    EXACT = "exact_holes"


class LayerNames:
    """Standardized semantic VCarve layer names and AutoCAD Color Index (ACI) colors."""

    COPPER_TRACES = "COPPER_TRACES"
    COPPER_POCKET_BOUNDARY = "COPPER_POCKET_BOUNDARY"
    MILL_SLOTS = "MILL_SLOTS"
    BOARD_OUTLINE = "BOARD_OUTLINE"

    @staticmethod
    def drill_layer(diameter_mm: float, units: Units = Units.MM) -> str:
        """Format a deterministic drill layer name grouped by diameter."""
        if units is Units.INCH:
            dia_in = diameter_mm / 25.4
            return f"DRILL_{dia_in:.4f}in"
        return f"DRILL_{diameter_mm:.2f}mm"


DEFAULT_LAYER_COLORS: dict[str, int] = {
    LayerNames.COPPER_TRACES: 1,           # Red
    LayerNames.COPPER_POCKET_BOUNDARY: 30, # Orange
    LayerNames.MILL_SLOTS: 6,              # Magenta
    LayerNames.BOARD_OUTLINE: 7,           # White / Black in VCarve
}
DEFAULT_DRILL_ACI_COLOR = 4                # Cyan


@dataclass
class ExportSettings:
    """User-configurable export settings initialized to project defaults."""

    copper_layer: str = "B.Cu"
    mirror_x: bool = True
    origin_mode: OriginMode = OriginMode.BBOX_BOTTOM_LEFT
    units: Units = Units.MM
    pad_hole_mode: PadHoleMode = PadHoleMode.SOLID
    pilot_hole_diameter_mm: float = 0.40
    tool_diameter_mm: float = 0.80
    arc_tolerance_mm: float = 0.01
    export_drills: bool = True
    include_via_drills: bool = True
    drill_merge_tolerance_mm: float = 0.0
    include_pocket_boundary: bool = False
    pocket_boundary_offset_mm: float = -0.40
    export_svg_preview: bool = False
    fallback_aux_to_bbox: bool = True
    output_path: Optional[Path] = None
