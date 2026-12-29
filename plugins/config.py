"""Configuration models and locked-in defaults for KiCad -> VCarve export."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import json
import math
from pathlib import Path
from typing import Mapping, Optional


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


class ToolType(str, Enum):
    """CNC cutting tool geometry used for copper trace isolation."""

    END_MILL = "end_mill"
    VBIT_30 = "vbit_30"
    VBIT_45 = "vbit_45"

    @property
    def angle_degrees(self) -> Optional[float]:
        """Included V-angle in degrees for angled bits, or None for straight end mills."""
        if self is ToolType.VBIT_30:
            return 30.0
        if self is ToolType.VBIT_45:
            return 45.0
        return None


def calculate_angled_bit_cut_width_mm(
    angle_degrees: float,
    tip_diameter_mm: float = 0.10,
    cut_depth_mm: float = 0.10,
) -> float:
    """Calculate effective copper-surface cut width (mm) for an angled V-bit / engraving cutter.

    Formula:
        W_eff = tip_diameter_mm + 2 * cut_depth_mm * tan(angle_degrees / 2)
    """
    if angle_degrees <= 0.0 or angle_degrees >= 180.0:
        raise ValueError("Bit included angle must be between 0 and 180 degrees.")
    if tip_diameter_mm < 0.0:
        raise ValueError("V-bit tip flat diameter cannot be negative.")
    if cut_depth_mm <= 0.0:
        raise ValueError("Copper isolation cut depth must be greater than 0 mm.")

    half_angle_rad = math.radians(angle_degrees * 0.5)
    return tip_diameter_mm + (2.0 * cut_depth_mm * math.tan(half_angle_rad))


class LayerNames:
    """Standardized semantic VCarve layer names and AutoCAD Color Index (ACI) colors."""

    COPPER_TRACES = "COPPER_TRACES"
    COPPER_POCKET_BOUNDARY = "COPPER_POCKET_BOUNDARY"
    MILL_SLOTS = "MILL_SLOTS"
    BOARD_OUTLINE = "BOARD_OUTLINE"
    ALIGNMENT_PINS = "ALIGNMENT_PINS"
    LASER_COPPER_KEEP = "LASER_COPPER_KEEP"
    LASER_BOARD_CUT = "LASER_BOARD_CUT"
    LASER_INTERNAL_CUT = "LASER_INTERNAL_CUT"
    LASER_DRILLS = "LASER_DRILLS"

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
    LayerNames.ALIGNMENT_PINS: 3,          # Green
    LayerNames.LASER_COPPER_KEEP: 2,       # Yellow
    LayerNames.LASER_BOARD_CUT: 5,         # Blue
    LayerNames.LASER_INTERNAL_CUT: 4,      # Cyan
    LayerNames.LASER_DRILLS: 6,            # Magenta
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
    tool_type: ToolType = ToolType.END_MILL
    tool_diameter_mm: float = 0.80
    vbit_tip_diameter_mm: float = 0.10
    vbit_cut_depth_mm: float = 0.10
    arc_tolerance_mm: float = 0.01
    export_drills: bool = True
    include_via_drills: bool = True
    drill_merge_tolerance_mm: float = 0.0
    include_pocket_boundary: bool = False
    pocket_boundary_offset_mm: float = -0.40
    export_svg_preview: bool = False
    run_dfm_check_before_export: bool = True
    fallback_aux_to_bbox: bool = True
    generate_alignment_holes: bool = False
    alignment_hole_diameter_mm: float = 3.175
    alignment_hole_edge_offset_mm: float = 5.0
    alignment_hole_spacing_mm: float = 25.0
    generate_laser_layers: bool = False
    laser_kerf_mm: float = 0.15
    output_path: Optional[Path] = None

    @property
    def effective_tool_diameter_mm(self) -> float:
        """Effective cutting width (mm) at the copper surface for the selected tool."""
        angle = self.tool_type.angle_degrees
        if angle is not None:
            return calculate_angled_bit_cut_width_mm(
                angle_degrees=angle,
                tip_diameter_mm=self.vbit_tip_diameter_mm,
                cut_depth_mm=self.vbit_cut_depth_mm,
            )
        return self.tool_diameter_mm

    @property
    def tool_description(self) -> str:
        """Human-readable summary of the active milling tool and effective cut width."""
        angle = self.tool_type.angle_degrees
        if angle is not None:
            return (
                f"{int(angle)}° Angled V-Bit "
                f"({self.vbit_tip_diameter_mm:.2f} mm tip @ {self.vbit_cut_depth_mm:.2f} mm depth "
                f"-> {self.effective_tool_diameter_mm:.3f} mm cut)"
            )
        return f"{self.tool_diameter_mm:.2f} mm End Mill"

    def with_angled_bit(
        self,
        angle_degrees: int = 30,
        tip_diameter_mm: float = 0.10,
        cut_depth_mm: float = 0.10,
    ) -> ExportSettings:
        """Return a copy of these settings configured for a 30° or 45° angled V-bit."""
        return use_angled_bit(
            settings=self,
            angle_degrees=angle_degrees,
            tip_diameter_mm=tip_diameter_mm,
            cut_depth_mm=cut_depth_mm,
        )

    def to_json_dict(self) -> dict[str, object]:
        """Serialize settings to a JSON-compatible dictionary."""
        return {
            "schema_version": 3,
            "copper_layer": self.copper_layer,
            "mirror_x": self.mirror_x,
            "origin_mode": self.origin_mode.value,
            "units": self.units.value,
            "pad_hole_mode": self.pad_hole_mode.value,
            "pilot_hole_diameter_mm": round(self.pilot_hole_diameter_mm, 4),
            "tool_type": self.tool_type.value,
            "tool_diameter_mm": round(self.tool_diameter_mm, 4),
            "vbit_tip_diameter_mm": round(self.vbit_tip_diameter_mm, 4),
            "vbit_cut_depth_mm": round(self.vbit_cut_depth_mm, 4),
            "arc_tolerance_mm": round(self.arc_tolerance_mm, 5),
            "export_drills": self.export_drills,
            "include_via_drills": self.include_via_drills,
            "drill_merge_tolerance_mm": round(self.drill_merge_tolerance_mm, 4),
            "include_pocket_boundary": self.include_pocket_boundary,
            "pocket_boundary_offset_mm": round(self.pocket_boundary_offset_mm, 4),
            "export_svg_preview": self.export_svg_preview,
            "run_dfm_check_before_export": self.run_dfm_check_before_export,
            "fallback_aux_to_bbox": self.fallback_aux_to_bbox,
            "generate_alignment_holes": self.generate_alignment_holes,
            "alignment_hole_diameter_mm": round(self.alignment_hole_diameter_mm, 4),
            "alignment_hole_edge_offset_mm": round(self.alignment_hole_edge_offset_mm, 4),
            "alignment_hole_spacing_mm": round(self.alignment_hole_spacing_mm, 4),
            "generate_laser_layers": self.generate_laser_layers,
            "laser_kerf_mm": round(self.laser_kerf_mm, 4),
            "output_path": str(self.output_path) if self.output_path else None,
        }

    @classmethod
    def from_json_dict(cls, data: Mapping[str, object]) -> ExportSettings:
        """Deserialize settings from a dictionary, gracefully falling back to defaults."""
        defaults = cls()

        def _enum_val(enum_cls: type, key: str, fallback: object) -> object:
            raw = data.get(key)
            if isinstance(raw, str):
                try:
                    return enum_cls(raw)
                except ValueError:
                    return fallback
            return fallback

        def _float_val(key: str, fallback: float) -> float:
            raw = data.get(key)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                return float(raw)
            if isinstance(raw, str):
                try:
                    return float(raw)
                except ValueError:
                    return fallback
            return fallback

        def _bool_val(key: str, fallback: bool) -> bool:
            raw = data.get(key)
            return raw if isinstance(raw, bool) else fallback

        raw_layer = data.get("copper_layer")
        copper_layer = (
            raw_layer.strip()
            if isinstance(raw_layer, str) and raw_layer.strip()
            else defaults.copper_layer
        )

        raw_out = data.get("output_path")
        out_path = (
            Path(raw_out)
            if isinstance(raw_out, str) and raw_out.strip()
            else None
        )

        return cls(
            copper_layer=copper_layer,
            mirror_x=_bool_val("mirror_x", defaults.mirror_x),
            origin_mode=_enum_val(OriginMode, "origin_mode", defaults.origin_mode),  # type: ignore[arg-type]
            units=_enum_val(Units, "units", defaults.units),  # type: ignore[arg-type]
            pad_hole_mode=_enum_val(PadHoleMode, "pad_hole_mode", defaults.pad_hole_mode),  # type: ignore[arg-type]
            pilot_hole_diameter_mm=_float_val(
                "pilot_hole_diameter_mm", defaults.pilot_hole_diameter_mm
            ),
            tool_type=_enum_val(ToolType, "tool_type", defaults.tool_type),  # type: ignore[arg-type]
            tool_diameter_mm=_float_val("tool_diameter_mm", defaults.tool_diameter_mm),
            vbit_tip_diameter_mm=_float_val(
                "vbit_tip_diameter_mm", defaults.vbit_tip_diameter_mm
            ),
            vbit_cut_depth_mm=_float_val(
                "vbit_cut_depth_mm", defaults.vbit_cut_depth_mm
            ),
            arc_tolerance_mm=_float_val("arc_tolerance_mm", defaults.arc_tolerance_mm),
            export_drills=_bool_val("export_drills", defaults.export_drills),
            include_via_drills=_bool_val(
                "include_via_drills", defaults.include_via_drills
            ),
            drill_merge_tolerance_mm=_float_val(
                "drill_merge_tolerance_mm", defaults.drill_merge_tolerance_mm
            ),
            include_pocket_boundary=_bool_val(
                "include_pocket_boundary", defaults.include_pocket_boundary
            ),
            pocket_boundary_offset_mm=_float_val(
                "pocket_boundary_offset_mm", defaults.pocket_boundary_offset_mm
            ),
            export_svg_preview=_bool_val(
                "export_svg_preview", defaults.export_svg_preview
            ),
            run_dfm_check_before_export=_bool_val(
                "run_dfm_check_before_export", defaults.run_dfm_check_before_export
            ),
            fallback_aux_to_bbox=_bool_val(
                "fallback_aux_to_bbox", defaults.fallback_aux_to_bbox
            ),
            generate_alignment_holes=_bool_val(
                "generate_alignment_holes", defaults.generate_alignment_holes
            ),
            alignment_hole_diameter_mm=_float_val(
                "alignment_hole_diameter_mm", defaults.alignment_hole_diameter_mm
            ),
            alignment_hole_edge_offset_mm=_float_val(
                "alignment_hole_edge_offset_mm", defaults.alignment_hole_edge_offset_mm
            ),
            alignment_hole_spacing_mm=_float_val(
                "alignment_hole_spacing_mm", defaults.alignment_hole_spacing_mm
            ),
            generate_laser_layers=_bool_val(
                "generate_laser_layers", defaults.generate_laser_layers
            ),
            laser_kerf_mm=_float_val("laser_kerf_mm", defaults.laser_kerf_mm),
            output_path=out_path,
        )


def use_angled_bit(
    settings: Optional[ExportSettings] = None,
    angle_degrees: int = 30,
    tip_diameter_mm: float = 0.10,
    cut_depth_mm: float = 0.10,
) -> ExportSettings:
    """Configure ExportSettings to use a 30° or 45° angled V-bit instead of the 0.80 mm end mill."""
    if angle_degrees == 30:
        selected_type = ToolType.VBIT_30
    elif angle_degrees == 45:
        selected_type = ToolType.VBIT_45
    else:
        raise ValueError(
            f"Unsupported angled bit preset {angle_degrees}°; expected 30 or 45."
        )

    # Validate geometry parameters eagerly
    calculate_angled_bit_cut_width_mm(
        angle_degrees=float(angle_degrees),
        tip_diameter_mm=tip_diameter_mm,
        cut_depth_mm=cut_depth_mm,
    )

    base = settings if settings is not None else ExportSettings()
    return replace(
        base,
        tool_type=selected_type,
        vbit_tip_diameter_mm=float(tip_diameter_mm),
        vbit_cut_depth_mm=float(cut_depth_mm),
    )


def project_config_path_for_board(board_filename: Path | str | None) -> Optional[Path]:
    """Return <project_dir>/<board_stem>.vcarve.json for a saved .kicad_pcb file."""
    if not board_filename:
        return None
    raw = str(board_filename).strip()
    if not raw:
        return None
    board_path = Path(raw)
    return board_path.with_name(f"{board_path.stem}.vcarve.json")


def save_project_settings(
    settings: ExportSettings,
    config_path: Path | str,
) -> Path:
    """Write ExportSettings to a per-project .vcarve.json file."""
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(settings.to_json_dict(), indent=2) + "\n"
    path.write_text(payload, encoding="utf-8")
    return path


def load_project_settings(config_path: Path | str) -> Optional[ExportSettings]:
    """Load ExportSettings from a .vcarve.json file, returning None if missing or corrupt."""
    path = Path(config_path)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        return ExportSettings.from_json_dict(raw)
    except Exception:
        return None
