"""Zero-dependency AutoCAD 2000 (AC1015) DXF writer tailored for Vectric VCarve.

Features:
- Writes explicit $INSUNITS (4 = mm, 1 = inches) and $EXTMIN / $EXTMAX so VCarve
  opens files at exact physical scale without unit-mismatch prompts.
- Writes complete AC1015 TABLES, BLOCKS, ENTITIES, and root OBJECTS dictionary
  with unique hex handles for full compatibility with VCarve's DXF importer.
- Exports closed LWPOLYLINE contours (flag 70 = 1) without duplicate end-points
  to avoid zero-length span warnings in VCarve's Vector Validator.
- Supports true CIRCLE entities for through-hole drilling toolpaths.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from ..config import (
    DEFAULT_DRILL_ACI_COLOR,
    DEFAULT_LAYER_COLORS,
    LayerNames,
    Units,
)
from ..geometry.coords import Point2D
from ..geometry.copper_union import ExtractedBoardGeometry, flatten_copper_contours


@dataclass(frozen=True)
class DxfLayer:
    """Layer definition with semantic VCarve name and AutoCAD Color Index (1..255)."""

    name: str
    aci_color: int = 7


@dataclass(frozen=True)
class DxfPolyline:
    """A 2D LWPOLYLINE entity."""

    layer: str
    vertices: list[Point2D]
    closed: bool = True


@dataclass(frozen=True)
class DxfCircle:
    """A true 2D CIRCLE entity (used for VCarve Drilling toolpaths)."""

    layer: str
    center: Point2D
    diameter: float


class _HandleAllocator:
    """Sequential hexadecimal DXF handle generator."""

    def __init__(self, start: int = 0x10) -> None:
        self._next = start

    def next_hex(self) -> str:
        val = f"{self._next:X}"
        self._next += 1
        return val

    @property
    def handseed_hex(self) -> str:
        return f"{self._next + 16:X}"


@dataclass
class DxfDocument:
    """In-memory AC1015 DXF document builder."""

    units: Units = Units.MM
    layers: dict[str, DxfLayer] = field(default_factory=dict)
    polylines: list[DxfPolyline] = field(default_factory=list)
    circles: list[DxfCircle] = field(default_factory=list)

    def ensure_layer(self, name: str, aci_color: int | None = None) -> None:
        if name in self.layers:
            return
        if aci_color is None:
            aci_color = DEFAULT_LAYER_COLORS.get(
                name,
                DEFAULT_DRILL_ACI_COLOR if name.startswith("DRILL_") else 7,
            )
        self.layers[name] = DxfLayer(name=name, aci_color=aci_color)

    def add_polyline(
        self,
        layer: str,
        vertices: Sequence[Point2D],
        closed: bool = True,
        aci_color: int | None = None,
    ) -> None:
        pts = list(vertices)
        min_pts = 3 if closed else 2
        if len(pts) < min_pts:
            return
        self.ensure_layer(layer, aci_color=aci_color)
        self.polylines.append(DxfPolyline(layer=layer, vertices=pts, closed=closed))

    def add_circle(
        self,
        layer: str,
        center: Point2D,
        diameter: float,
        aci_color: int | None = None,
    ) -> None:
        if diameter <= 0.0:
            return
        self.ensure_layer(layer, aci_color=aci_color)
        self.circles.append(DxfCircle(layer=layer, center=center, diameter=diameter))

    def compute_extents(self) -> tuple[Point2D, Point2D]:
        """Calculate (min_x, min_y), (max_x, max_y) across all entities."""
        xs: list[float] = []
        ys: list[float] = []

        for poly in self.polylines:
            for x, y in poly.vertices:
                xs.append(x)
                ys.append(y)

        for circ in self.circles:
            r = circ.diameter * 0.5
            xs.extend((circ.center[0] - r, circ.center[0] + r))
            ys.extend((circ.center[1] - r, circ.center[1] + r))

        if not xs or not ys:
            return ((0.0, 0.0), (0.0, 0.0))
        return ((min(xs), min(ys)), (max(xs), max(ys)))

    def to_dxf_string(self) -> str:
        """Serialize document to an AutoCAD 2000 (AC1015) DXF string."""
        h = _HandleAllocator(start=0x30)

        # Fixed structural handles for AC1015 compatibility
        h_vport_tbl = "1"
        h_ltype_tbl = "2"
        h_layer_tbl = "3"
        h_style_tbl = "4"
        h_view_tbl = "5"
        h_ucs_tbl = "6"
        h_appid_tbl = "7"
        h_dimstyle_tbl = "8"
        h_btr_tbl = "9"

        h_ltype_byblock = "14"
        h_ltype_bylayer = "15"
        h_ltype_cont = "16"
        h_layer_0 = "10"
        h_style_std = "11"
        h_appid_acad = "12"
        h_vport_active = "13"
        h_dimstyle_std = "1D"

        h_btr_model = "1F"
        h_blk_model = "20"
        h_endblk_model = "21"
        h_btr_paper = "1B"
        h_blk_paper = "1C"
        h_endblk_paper = "1E"

        h_root_dict = "C"
        h_group_dict = "D"

        # Pre-allocate entity & layer handles so $HANDSEED in HEADER is exact
        layer_handles: dict[str, str] = {}
        for lname in self.layers:
            if lname != "0":
                layer_handles[lname] = h.next_hex()

        poly_handles = [h.next_hex() for _ in self.polylines]
        circle_handles = [h.next_hex() for _ in self.circles]

        (min_x, min_y), (max_x, max_y) = self.compute_extents()
        lines: list[str] = []

        def pair(code: int, value: object) -> None:
            lines.append(f"{code:3d}")
            lines.append(str(value))

        # --- HEADER SECTION ---
        pair(0, "SECTION")
        pair(2, "HEADER")
        pair(9, "$ACADVER")
        pair(1, "AC1015")
        pair(9, "$HANDSEED")
        pair(5, h.handseed_hex)
        pair(9, "$INSUNITS")
        pair(70, self.units.dxf_insunits)
        pair(9, "$MEASUREMENT")
        pair(70, 1 if self.units is Units.MM else 0)
        pair(9, "$EXTMIN")
        pair(10, f"{min_x:.6f}")
        pair(20, f"{min_y:.6f}")
        pair(30, "0.0")
        pair(9, "$EXTMAX")
        pair(10, f"{max_x:.6f}")
        pair(20, f"{max_y:.6f}")
        pair(30, "0.0")
        pair(0, "ENDSEC")

        # --- TABLES SECTION ---
        pair(0, "SECTION")
        pair(2, "TABLES")

        # VPORT
        pair(0, "TABLE")
        pair(2, "VPORT")
        pair(5, h_vport_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 1)
        pair(0, "VPORT")
        pair(5, h_vport_active)
        pair(330, h_vport_tbl)
        pair(100, "AcDbSymbolTableRecord")
        pair(100, "AcDbViewportTableRecord")
        pair(2, "*Active")
        pair(70, 0)
        pair(10, "0.0")
        pair(20, "0.0")
        pair(11, "1.0")
        pair(21, "1.0")
        pair(12, f"{(min_x + max_x) * 0.5:.6f}")
        pair(22, f"{(min_y + max_y) * 0.5:.6f}")
        pair(13, "0.0")
        pair(23, "0.0")
        pair(14, "10.0")
        pair(24, "10.0")
        pair(15, "10.0")
        pair(25, "10.0")
        pair(16, "0.0")
        pair(26, "0.0")
        pair(36, "1.0")
        pair(17, "0.0")
        pair(27, "0.0")
        pair(37, "0.0")
        pair(40, f"{max(10.0, max_y - min_y):.6f}")
        pair(41, "1.5")
        pair(42, "50.0")
        pair(43, "0.0")
        pair(44, "0.0")
        pair(50, "0.0")
        pair(51, "0.0")
        pair(71, 0)
        pair(72, 100)
        pair(73, 1)
        pair(74, 3)
        pair(75, 0)
        pair(76, 0)
        pair(77, 0)
        pair(78, 0)
        pair(0, "ENDTAB")

        # LTYPE
        pair(0, "TABLE")
        pair(2, "LTYPE")
        pair(5, h_ltype_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 3)
        for lt_handle, lt_name, lt_desc in (
            (h_ltype_byblock, "ByBlock", ""),
            (h_ltype_bylayer, "ByLayer", ""),
            (h_ltype_cont, "Continuous", "Solid line"),
        ):
            pair(0, "LTYPE")
            pair(5, lt_handle)
            pair(330, h_ltype_tbl)
            pair(100, "AcDbSymbolTableRecord")
            pair(100, "AcDbLinetypeTableRecord")
            pair(2, lt_name)
            pair(70, 0)
            pair(3, lt_desc)
            pair(72, 65)
            pair(73, 0)
            pair(40, "0.0")
        pair(0, "ENDTAB")

        # LAYER
        custom_layers = [lyr for lname, lyr in self.layers.items() if lname != "0"]
        pair(0, "TABLE")
        pair(2, "LAYER")
        pair(5, h_layer_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 1 + len(custom_layers))

        # Default layer "0"
        pair(0, "LAYER")
        pair(5, h_layer_0)
        pair(330, h_layer_tbl)
        pair(100, "AcDbSymbolTableRecord")
        pair(100, "AcDbLayerTableRecord")
        pair(2, "0")
        pair(70, 0)
        pair(62, 7)
        pair(6, "Continuous")
        pair(390, "0")

        for lyr in custom_layers:
            pair(0, "LAYER")
            pair(5, layer_handles[lyr.name])
            pair(330, h_layer_tbl)
            pair(100, "AcDbSymbolTableRecord")
            pair(100, "AcDbLayerTableRecord")
            pair(2, lyr.name)
            pair(70, 0)
            pair(62, lyr.aci_color)
            pair(6, "Continuous")
            pair(390, "0")
        pair(0, "ENDTAB")

        # STYLE
        pair(0, "TABLE")
        pair(2, "STYLE")
        pair(5, h_style_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 1)
        pair(0, "STYLE")
        pair(5, h_style_std)
        pair(330, h_style_tbl)
        pair(100, "AcDbSymbolTableRecord")
        pair(100, "AcDbTextStyleTableRecord")
        pair(2, "Standard")
        pair(70, 0)
        pair(40, "0.0")
        pair(41, "1.0")
        pair(50, "0.0")
        pair(71, 0)
        pair(42, "2.5")
        pair(3, "txt")
        pair(4, "")
        pair(0, "ENDTAB")

        # VIEW (empty)
        pair(0, "TABLE")
        pair(2, "VIEW")
        pair(5, h_view_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 0)
        pair(0, "ENDTAB")

        # UCS (empty)
        pair(0, "TABLE")
        pair(2, "UCS")
        pair(5, h_ucs_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 0)
        pair(0, "ENDTAB")

        # APPID
        pair(0, "TABLE")
        pair(2, "APPID")
        pair(5, h_appid_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 1)
        pair(0, "APPID")
        pair(5, h_appid_acad)
        pair(330, h_appid_tbl)
        pair(100, "AcDbSymbolTableRecord")
        pair(100, "AcDbRegAppTableRecord")
        pair(2, "ACAD")
        pair(70, 0)
        pair(0, "ENDTAB")

        # DIMSTYLE
        pair(0, "TABLE")
        pair(2, "DIMSTYLE")
        pair(5, h_dimstyle_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 1)
        pair(100, "AcDbDimStyleTable")
        pair(71, 0)
        pair(0, "DIMSTYLE")
        pair(105, h_dimstyle_std)
        pair(330, h_dimstyle_tbl)
        pair(100, "AcDbSymbolTableRecord")
        pair(100, "AcDbDimStyleTableRecord")
        pair(2, "Standard")
        pair(70, 0)
        pair(340, h_style_std)
        pair(0, "ENDTAB")

        # BLOCK_RECORD
        pair(0, "TABLE")
        pair(2, "BLOCK_RECORD")
        pair(5, h_btr_tbl)
        pair(330, "0")
        pair(100, "AcDbSymbolTable")
        pair(70, 2)
        for btr_h, btr_name in (
            (h_btr_model, "*Model_Space"),
            (h_btr_paper, "*Paper_Space"),
        ):
            pair(0, "BLOCK_RECORD")
            pair(5, btr_h)
            pair(330, h_btr_tbl)
            pair(100, "AcDbSymbolTableRecord")
            pair(100, "AcDbBlockTableRecord")
            pair(2, btr_name)
        pair(0, "ENDTAB")

        pair(0, "ENDSEC")

        # --- BLOCKS SECTION ---
        pair(0, "SECTION")
        pair(2, "BLOCKS")
        for btr_h, blk_h, end_h, bname in (
            (h_btr_model, h_blk_model, h_endblk_model, "*Model_Space"),
            (h_btr_paper, h_blk_paper, h_endblk_paper, "*Paper_Space"),
        ):
            pair(0, "BLOCK")
            pair(5, blk_h)
            pair(330, btr_h)
            pair(100, "AcDbEntity")
            pair(8, "0")
            pair(100, "AcDbBlockBegin")
            pair(2, bname)
            pair(70, 0)
            pair(10, "0.0")
            pair(20, "0.0")
            pair(30, "0.0")
            pair(3, bname)
            pair(1, "")
            pair(0, "ENDBLK")
            pair(5, end_h)
            pair(330, btr_h)
            pair(100, "AcDbEntity")
            pair(8, "0")
            pair(100, "AcDbBlockEnd")
        pair(0, "ENDSEC")

        # --- ENTITIES SECTION ---
        pair(0, "SECTION")
        pair(2, "ENTITIES")

        for ent_h, poly in zip(poly_handles, self.polylines):
            pair(0, "LWPOLYLINE")
            pair(5, ent_h)
            pair(330, h_btr_model)
            pair(100, "AcDbEntity")
            pair(8, poly.layer)
            pair(100, "AcDbPolyline")
            pair(90, len(poly.vertices))
            pair(70, 1 if poly.closed else 0)
            pair(43, "0.0")
            for vx, vy in poly.vertices:
                pair(10, f"{vx:.6f}")
                pair(20, f"{vy:.6f}")

        for ent_h, circ in zip(circle_handles, self.circles):
            pair(0, "CIRCLE")
            pair(5, ent_h)
            pair(330, h_btr_model)
            pair(100, "AcDbEntity")
            pair(8, circ.layer)
            pair(100, "AcDbCircle")
            pair(10, f"{circ.center[0]:.6f}")
            pair(20, f"{circ.center[1]:.6f}")
            pair(30, "0.0")
            pair(40, f"{circ.diameter * 0.5:.6f}")

        pair(0, "ENDSEC")

        # --- OBJECTS SECTION (Root dictionary required by AC1015 spec) ---
        pair(0, "SECTION")
        pair(2, "OBJECTS")
        pair(0, "DICTIONARY")
        pair(5, h_root_dict)
        pair(330, "0")
        pair(100, "AcDbDictionary")
        pair(281, 1)
        pair(3, "ACAD_GROUP")
        pair(350, h_group_dict)
        pair(0, "DICTIONARY")
        pair(5, h_group_dict)
        pair(330, h_root_dict)
        pair(100, "AcDbDictionary")
        pair(281, 1)
        pair(0, "ENDSEC")

        pair(0, "EOF")
        return "\n".join(lines) + "\n"

    def save(self, path: Path | str) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(self.to_dxf_string(), encoding="ascii")
        return out_path


def export_geometry_to_dxf(
    geometry: ExtractedBoardGeometry,
    output_path: Path | str,
    units: Units = Units.MM,
) -> Path:
    """Write ExtractedBoardGeometry onto standardized semantic VCarve DXF layers."""
    doc = DxfDocument(units=units)

    for contour in flatten_copper_contours(geometry.copper_regions):
        doc.add_polyline(LayerNames.COPPER_TRACES, contour, closed=True)

    for boundary in geometry.pocket_boundaries:
        doc.add_polyline(LayerNames.COPPER_POCKET_BOUNDARY, boundary, closed=True)

    for dgroup in geometry.drill_groups:
        for center in dgroup.centers:
            doc.add_circle(dgroup.layer_name, center, dgroup.diameter_units)

    for slot in geometry.internal_cutouts:
        doc.add_polyline(LayerNames.MILL_SLOTS, slot, closed=True)

    for outline in geometry.board_outlines:
        doc.add_polyline(LayerNames.BOARD_OUTLINE, outline, closed=True)

    for center in geometry.alignment_hole_centers:
        doc.add_circle(
            LayerNames.ALIGNMENT_PINS,
            center,
            geometry.alignment_hole_diameter,
        )

    for contour in flatten_copper_contours(geometry.laser_copper_regions):
        doc.add_polyline(LayerNames.LASER_COPPER_KEEP, contour, closed=True)

    for outline in geometry.laser_board_outlines:
        doc.add_polyline(LayerNames.LASER_BOARD_CUT, outline, closed=True)

    for slot in geometry.laser_internal_cutouts:
        doc.add_polyline(LayerNames.LASER_INTERNAL_CUT, slot, closed=True)

    for center, diameter in geometry.laser_drill_holes:
        doc.add_circle(LayerNames.LASER_DRILLS, center, diameter)

    return doc.save(output_path)
