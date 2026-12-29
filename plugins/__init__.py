"""KiCad ActionPlugin package entry point.

When loaded inside KiCad's PCB Editor GUI (kicad.exe / pcbnew.exe), automatically
registers KiCadToVCarvePlugin. When imported in headless Python (CLI or tests),
skips GUI registration cleanly so C++ PgmOrNull() assertions are not triggered.
"""

from __future__ import annotations

from pathlib import Path
import sys


def _is_running_inside_kicad_gui() -> bool:
    exe_stem = Path(sys.executable).stem.lower()
    if exe_stem in {"kicad", "pcbnew"}:
        return True
    try:
        import pcbnew

        # LoadPlugins() populates PLUGIN_DIRECTORIES_SEARCH right before importing plugins
        return bool(getattr(pcbnew, "PLUGIN_DIRECTORIES_SEARCH", ""))
    except ImportError:
        return False


if _is_running_inside_kicad_gui():
    try:
        from .plugin import KiCadToVCarvePlugin

        KiCadToVCarvePlugin().register()
    except Exception as exc:  # pragma: no cover - defensive guard for KiCad startup
        print(f"[KiCadToVCarve] Plugin registration skipped/failed: {exc}", file=sys.stderr)
