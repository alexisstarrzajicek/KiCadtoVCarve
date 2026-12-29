# Agent Search Index

Use this as a first lookup before broad searches. Paths are relative to the repository root.

## Main workflows

| Need to change | Start here | Key symbols |
|---|---|---|
| KiCad plugin action / export flow | `plugins/plugin.py` | `KiCadToVCarvePlugin`, `run_headless_export`, `format_board_summary` |
| Export dialog, setting validation, DFM button | `plugins/ui_dialog.py` | `VCarveExportDialog`, `discover_board_copper_layers` |
| Defaults, tool configuration, registration/laser settings, project JSON | `plugins/config.py` | `ExportSettings`, `LayerNames`, `ToolType`, `calculate_angled_bit_cut_width_mm`, `use_angled_bit`, `load_project_settings`, `save_project_settings` |
| Copper union, registration holes, laser offsets | `plugins/geometry/copper_union.py` | `build_copper_union_polyset`, `_offset_polyset`, `extract_board_geometry`, `flatten_copper_contours` |
| Coordinates, mirroring, origin transforms | `plugins/geometry/coords.py` | `CoordinateTransformer`, `extract_board_bbox_nm`, `clean_closed_ring` |
| Drill holes, slot geometry, pocket boundary | `plugins/geometry/extractor.py` | `extract_circular_drills_and_slot_polyset`, `cluster_drill_diameters_mm`, `build_pocket_boundary_polyset` |
| CNC clearance / slot-width DFM | `plugins/geometry/dfm_check.py` | `run_dfm_check`, `DfmReport` |
| DXF entities, layers, and serialization | `plugins/exporters/dxf_writer.py` | `DxfDocument`, `export_geometry_to_dxf` |
| SVG preview output | `plugins/exporters/svg_writer.py` | `geometry_to_svg_string`, `export_geometry_to_svg` |
| KiCad startup registration | `plugins/__init__.py` | `_is_running_inside_kicad_gui` |
| PCM ZIP packaging | `tools/package_pcm.py` | `load_manifest`, `package_files`, `build_archive` |

## Search workflow

1. Pick the row matching the requested behavior and inspect that module first.
2. Follow direct imports/callers only if the behavior crosses a module boundary.
3. Use a scoped symbol search, for example:
   `rg "run_dfm_check|effective_tool_diameter_mm" plugins`
4. For expected behavior, tests are local under `tests/` (ignored by Git):
   - `test_phase0.py`: coordinate conversion, copper union, DXF basics.
   - `test_phase2.py`: drills, slots, drill grouping, SVG export.
   - `test_phase3.py`: DFM, project settings, angled-bit calculations and UI.
   - `test_ui_dialog.py`: dialog defaults, selection, and validation.
   - `test_phase4_features.py`: saved-board fixtures, registration pins, laser offsets, and DXF/SVG output.
5. Run the fixture-backed pytest suite in KiCad's Python runtime:
   `G:\KiCad\bin\python.exe -m pytest -q`

## Cross-cutting behavior

- Tool effective width and 30°/45° V-bit calculations: `plugins/config.py`.
- Copper clearance and slot warnings use the active effective cut width: `plugins/geometry/dfm_check.py`.
- Export settings are assembled in the dialog and consumed by `plugins/plugin.py`.
- New exported geometry must be added to `ExtractedBoardGeometry`, then wired in both DXF and SVG exporters as appropriate.
- Optional `ALIGNMENT_PINS` and `LASER_*` vector layers are generated in `plugins/geometry/copper_union.py`; laser layers leave milling vectors unchanged.
- Per-board settings use `<board-stem>.vcarve.json`; these generated files are ignored by Git.
- Phase 4 fixture board and pytest sources are local under `tests/`, which remains ignored by Git as requested.

The test files remain in the local working tree, but are intentionally excluded from Git by `/tests/`.
