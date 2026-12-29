#!/usr/bin/env python3
"""Build a reproducible KiCad PCM-compatible plugin archive.

Run from any working directory:
    python tools/package_pcm.py
    python tools/package_pcm.py --output path/to/package.zip

The archive installs under KICAD_3RD_PARTY/plugins/kicad_to_vcarve/.
It intentionally excludes tests, development docs, caches, and the repository
manifest; metadata.json is published separately by a PCM package repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = "plugins/kicad_to_vcarve"
REQUIRED_PLUGIN_FILES = (
    "plugins/__init__.py",
    "plugins/config.py",
    "plugins/plugin.py",
    "plugins/ui_dialog.py",
    "plugins/geometry/__init__.py",
    "plugins/geometry/coords.py",
    "plugins/geometry/copper_union.py",
    "plugins/geometry/dfm_check.py",
    "plugins/geometry/extractor.py",
    "plugins/exporters/__init__.py",
    "plugins/exporters/dxf_writer.py",
    "plugins/exporters/svg_writer.py",
    "plugins/resources/icon.png",
    "LICENSE",
)
VERSION_PATTERN = re.compile(r"^\d{1,4}(?:\.\d{1,4}(?:\.\d{1,6})?)?$")


def load_manifest() -> tuple[dict[str, object], str]:
    """Load metadata.json and return its manifest and newest declared version."""
    manifest_path = ROOT / "metadata.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("metadata.json must contain a JSON object.")

    identifier = manifest.get("identifier")
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("metadata.json is missing a non-empty package identifier.")

    versions = manifest.get("versions")
    if not isinstance(versions, list) or not versions or not isinstance(versions[0], dict):
        raise ValueError("metadata.json must declare at least one package version.")

    version = versions[0].get("version")
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise ValueError("The first metadata version must use major.minor.patch numeric format.")

    required = (
        "name",
        "description",
        "description_full",
        "identifier",
        "type",
        "author",
        "license",
        "resources",
        "versions",
    )
    missing = [key for key in required if key not in manifest]
    if missing:
        raise ValueError(f"metadata.json is missing required PCM fields: {', '.join(missing)}")

    author = manifest["author"]
    if not isinstance(author, dict) or not isinstance(author.get("contact"), dict):
        raise ValueError("metadata.json author must include name and a contact object.")

    return manifest, version


def validate_icon(path: Path) -> None:
    """Require a readable 64x64 PNG toolbar icon."""
    with path.open("rb") as icon:
        header = icon.read(24)
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Toolbar icon is not a valid PNG: {path}")
    width, height = struct.unpack(">II", header[16:24])
    if (width, height) != (64, 64):
        raise ValueError(f"Toolbar icon must be 64x64 pixels, got {width}x{height}.")


def package_files() -> list[tuple[Path, str]]:
    """Return source files paired with their archive-relative POSIX paths."""
    files: list[tuple[Path, str]] = []
    for relative in REQUIRED_PLUGIN_FILES:
        source = ROOT / relative
        if not source.is_file():
            raise FileNotFoundError(f"Required plugin file is missing: {relative}")
        if relative.startswith("plugins/"):
            package_relative = Path(relative).relative_to("plugins").as_posix()
        else:
            package_relative = relative
        archive_name = f"{PACKAGE_DIR}/{package_relative}"
        files.append((source, archive_name))

    validate_icon(ROOT / "plugins/resources/icon.png")
    return sorted(files, key=lambda item: item[1])


def build_archive(output_path: Path) -> tuple[int, str]:
    """Create deterministic ZIP archive and return (size_bytes, sha256_hex)."""
    load_manifest()
    files = package_files()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output_path, mode="w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for source, archive_name in files:
            info = ZipInfo(archive_name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, source.read_bytes())

    digest = hashlib.sha256(output_path.read_bytes()).hexdigest()
    return output_path.stat().st_size, digest


def main(argv: list[str] | None = None) -> int:
    """Build package archive and print path, size, and SHA-256 for release metadata."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="Output ZIP path (default: dist/kicad-to-vcarve-<manifest version>.zip).",
    )
    args = parser.parse_args(argv)

    try:
        _, version = load_manifest()
        output_path = args.output or ROOT / "dist" / f"kicad-to-vcarve-{version}.zip"
        output_path = output_path.resolve()
        size_bytes, digest = build_archive(output_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Packaging failed: {exc}", file=sys.stderr)
        return 1

    print(f"Package: {output_path}")
    print(f"Size: {size_bytes} bytes")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
