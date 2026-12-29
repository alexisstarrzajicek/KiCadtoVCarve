"""Layered SVG 1.1 exporter for browser visual inspection and vector CAM import.

Groups geometry into standardized semantic VCarve layers (<g id="...">) with
exact physical dimensions (mm or inches) and maps VCarve Y-up work coordinates
into SVG's Y-down coordinate system so Bottom-Left (0, 0) appears upright.
"""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Sequence

from ..config import LayerNames, Units
from ..geometry.coords import Point2D
from ..geometry.copper_union import ExtractedBoardGeometry, PolygonWithHoles


def _collect_bounds(
    geometry: ExtractedBoardGeometry,
) -> tuple[float, float, float, float]:
    """Compute (min_x, min_y, max_x, max_y) across all exported geometry."""
    xs: list[float] = []
    ys: list[float] = []

    for region in geometry.copper_regions:
        for pt in region.outer:
            xs.append(pt[0])
            ys.append(pt[1])
        for hole in region.holes:
            for pt in hole:
                xs.append(pt[0])
                ys.append(pt[1])

    for ring_group in (
        geometry.pocket_boundaries,
        geometry.board_outlines,
        geometry.internal_cutouts,
        geometry.laser_board_outlines,
        geometry.laser_internal_cutouts,
    ):
        for ring in ring_group:
            for pt in ring:
                xs.append(pt[0])
                ys.append(pt[1])

    for region in geometry.laser_copper_regions:
        for ring in (region.outer, *region.holes):
            for pt in ring:
                xs.append(pt[0])
                ys.append(pt[1])

    for dgroup in geometry.drill_groups:
        radius = dgroup.diameter_units * 0.5
        for cx, cy in dgroup.centers:
            xs.extend((cx - radius, cx + radius))
            ys.extend((cy - radius, cy + radius))

    for center in geometry.alignment_hole_centers:
        radius = geometry.alignment_hole_diameter * 0.5
        xs.extend((center[0] - radius, center[0] + radius))
        ys.extend((center[1] - radius, center[1] + radius))

    for center, diameter in geometry.laser_drill_holes:
        radius = diameter * 0.5
        xs.extend((center[0] - radius, center[0] + radius))
        ys.extend((center[1] - radius, center[1] + radius))

    if not xs or not ys:
        return (0.0, 0.0, max(1.0, geometry.board_width), max(1.0, geometry.board_height))
    return (min(xs), min(ys), max(xs), max(ys))


def _ring_to_svg_subpath(
    ring: Sequence[Point2D],
    max_y: float,
) -> str:
    """Format a closed polygon ring into an SVG path 'M ... L ... Z' clause."""
    if len(ring) < 3:
        return ""
    coords = [f"{x:.6f},{(max_y - y):.6f}" for x, y in ring]
    return f"M {coords[0]} L " + " L ".join(coords[1:]) + " Z"


def _region_to_svg_path_d(region: PolygonWithHoles, max_y: float) -> str:
    """Combine outer contour and inner holes into a compound even-odd SVG path."""
    parts = [_ring_to_svg_subpath(region.outer, max_y)]
    for hole in region.holes:
        sub = _ring_to_svg_subpath(hole, max_y)
        if sub:
            parts.append(sub)
    return " ".join(p for p in parts if p)


def geometry_to_svg_string(
    geometry: ExtractedBoardGeometry,
    units: Units = Units.MM,
) -> str:
    """Serialize ExtractedBoardGeometry to a layered SVG 1.1 document string."""
    min_x, min_y, max_x, max_y = _collect_bounds(geometry)
    pad = 1.0 if units is Units.MM else 0.04
    stroke_w = 0.06 if units is Units.MM else 0.0025

    vb_min_x = min_x - pad
    vb_min_y = -pad
    vb_width = max(1e-3, (max_x - min_x) + 2.0 * pad)
    vb_height = max(1e-3, (max_y - min_y) + 2.0 * pad)
    # In flipped Y: vcarve y == max_y -> svg_y == 0; vcarve y == min_y -> svg_y == max_y - min_y
    unit_suffix = units.value

    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            f'width="{vb_width:.6f}{unit_suffix}" '
            f'height="{vb_height:.6f}{unit_suffix}" '
            f'viewBox="{vb_min_x:.6f} {vb_min_y:.6f} {vb_width:.6f} {vb_height:.6f}">'
        ),
        "  <title>KiCad to Vectric VCarve Layered Preview</title>",
    ]

    # 1. BOARD_OUTLINE
    if geometry.board_outlines:
        lines.append(
            f'  <g id="{LayerNames.BOARD_OUTLINE}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.BOARD_OUTLINE}" '
            f'fill="none" stroke="#222222" stroke-width="{stroke_w:.5f}">'
        )
        for ring in geometry.board_outlines:
            d_attr = _ring_to_svg_subpath(ring, max_y)
            if d_attr:
                lines.append(f'    <path d="{d_attr}" />')
        lines.append("  </g>")

    # 2. COPPER_POCKET_BOUNDARY
    if geometry.pocket_boundaries:
        lines.append(
            f'  <g id="{LayerNames.COPPER_POCKET_BOUNDARY}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.COPPER_POCKET_BOUNDARY}" '
            f'fill="none" stroke="#E67E22" stroke-dasharray="{stroke_w * 4:.4f},{stroke_w * 3:.4f}" '
            f'stroke-width="{stroke_w:.5f}">'
        )
        for ring in geometry.pocket_boundaries:
            d_attr = _ring_to_svg_subpath(ring, max_y)
            if d_attr:
                lines.append(f'    <path d="{d_attr}" />')
        lines.append("  </g>")

    # 3. COPPER_TRACES
    if geometry.copper_regions:
        lines.append(
            f'  <g id="{LayerNames.COPPER_TRACES}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.COPPER_TRACES}" '
            f'fill="#D35400" fill-opacity="0.28" fill-rule="evenodd" '
            f'stroke="#C0392B" stroke-width="{stroke_w:.5f}">'
        )
        for region in geometry.copper_regions:
            d_attr = _region_to_svg_path_d(region, max_y)
            if d_attr:
                lines.append(f'    <path d="{d_attr}" />')
        lines.append("  </g>")

    # 4. MILL_SLOTS (internal cutouts + oblong pad slot drills)
    if geometry.internal_cutouts:
        lines.append(
            f'  <g id="{LayerNames.MILL_SLOTS}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.MILL_SLOTS}" '
            f'fill="#9B59B6" fill-opacity="0.20" stroke="#8E44AD" stroke-width="{stroke_w:.5f}">'
        )
        for slot in geometry.internal_cutouts:
            d_attr = _ring_to_svg_subpath(slot, max_y)
            if d_attr:
                lines.append(f'    <path d="{d_attr}" />')
        lines.append("  </g>")

    # 5. DRILL_<size> layers (true <circle> elements per bit diameter)
    for dgroup in geometry.drill_groups:
        safe_layer = escape(dgroup.layer_name, quote=True)
        radius = dgroup.diameter_units * 0.5
        lines.append(
            f'  <g id="{safe_layer}" '
            f'inkscape:groupmode="layer" inkscape:label="{safe_layer}" '
            f'fill="#00BCD4" fill-opacity="0.30" stroke="#00838F" stroke-width="{stroke_w:.5f}">'
        )
        for cx, cy in dgroup.centers:
            svg_y = max_y - cy
            lines.append(
                f'    <circle cx="{cx:.6f}" cy="{svg_y:.6f}" r="{radius:.6f}" />'
            )
        lines.append("  </g>")

    if geometry.alignment_hole_centers:
        lines.append(
            f'  <g id="{LayerNames.ALIGNMENT_PINS}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.ALIGNMENT_PINS}" '
            f'fill="none" stroke="#27AE60" stroke-width="{stroke_w:.5f}">'
        )
        radius = geometry.alignment_hole_diameter * 0.5
        for cx, cy in geometry.alignment_hole_centers:
            lines.append(
                f'    <circle cx="{cx:.6f}" cy="{(max_y - cy):.6f}" r="{radius:.6f}" />'
            )
        lines.append("  </g>")

    if geometry.laser_copper_regions:
        lines.append(
            f'  <g id="{LayerNames.LASER_COPPER_KEEP}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.LASER_COPPER_KEEP}" '
            f'fill="#F1C40F" fill-opacity="0.22" fill-rule="evenodd" '
            f'stroke="#B7950B" stroke-width="{stroke_w:.5f}">'
        )
        for region in geometry.laser_copper_regions:
            d_attr = _region_to_svg_path_d(region, max_y)
            if d_attr:
                lines.append(f'    <path d="{d_attr}" />')
        lines.append("  </g>")

    if geometry.laser_board_outlines:
        lines.append(
            f'  <g id="{LayerNames.LASER_BOARD_CUT}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.LASER_BOARD_CUT}" '
            f'fill="none" stroke="#2980B9" stroke-width="{stroke_w:.5f}">'
        )
        for ring in geometry.laser_board_outlines:
            d_attr = _ring_to_svg_subpath(ring, max_y)
            if d_attr:
                lines.append(f'    <path d="{d_attr}" />')
        lines.append("  </g>")

    if geometry.laser_internal_cutouts:
        lines.append(
            f'  <g id="{LayerNames.LASER_INTERNAL_CUT}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.LASER_INTERNAL_CUT}" '
            f'fill="none" stroke="#16A085" stroke-width="{stroke_w:.5f}">'
        )
        for ring in geometry.laser_internal_cutouts:
            d_attr = _ring_to_svg_subpath(ring, max_y)
            if d_attr:
                lines.append(f'    <path d="{d_attr}" />')
        lines.append("  </g>")

    if geometry.laser_drill_holes:
        lines.append(
            f'  <g id="{LayerNames.LASER_DRILLS}" '
            f'inkscape:groupmode="layer" inkscape:label="{LayerNames.LASER_DRILLS}" '
            f'fill="none" stroke="#8E44AD" stroke-width="{stroke_w:.5f}">'
        )
        for (cx, cy), diameter in geometry.laser_drill_holes:
            lines.append(
                f'    <circle cx="{cx:.6f}" cy="{(max_y - cy):.6f}" '
                f'r="{diameter * 0.5:.6f}" />'
            )
        lines.append("  </g>")

    lines.append("</svg>\n")
    return "\n".join(lines)


def export_geometry_to_svg(
    geometry: ExtractedBoardGeometry,
    output_path: Path | str,
    units: Units = Units.MM,
) -> Path:
    """Write ExtractedBoardGeometry to a layered SVG 1.1 file."""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        geometry_to_svg_string(geometry, units=units),
        encoding="utf-8",
    )
    return out_path
