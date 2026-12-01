"""Evidence bundling utilities for JEV experiments.

Provides functions to package evidence records into portable bundles
for offline analysis, comparison, and reporting. Bundles are pure data
with no side effects, suitable for mock-only testing.
"""

from __future__ import annotations

import json
import os
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional


@dataclass(frozen=True)
class BundleManifest:
    """Manifest describing an evidence bundle."""

    schema_version: int = 1
    bundle_version: str = "jev-evidence-bundle-v1"
    run_id: str = ""
    created_at: str = ""
    file_count: int = 0
    total_bytes: int = 0
    files: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "bundle_version": self.bundle_version,
            "run_id": self.run_id,
            "created_at": self.created_at,
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "files": list(self.files),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BundleManifest":
        return cls(
            schema_version=data.get("schema_version", 1),
            bundle_version=data.get("bundle_version", "jev-evidence-bundle-v1"),
            run_id=data.get("run_id", ""),
            created_at=data.get("created_at", ""),
            file_count=data.get("file_count", 0),
            total_bytes=data.get("total_bytes", 0),
            files=tuple(data.get("files", [])),
        )


def _now_iso() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def create_bundle(
    run_dir: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    *,
    compression: str = "gz",
) -> BundleManifest:
    """Create a compressed bundle from a run directory.

    The bundle includes all files in the run directory (events.jsonl,
    manifest.json, report.json) as a tar archive with optional compression.

    Args:
        run_dir: Path to the run directory (e.g., evidence_root/run_id)
        output_path: Path for the output bundle file
        compression: Compression algorithm ('gz', 'bz2', 'xz', or None)

    Returns:
        BundleManifest describing the created bundle.
    """
    run_path = Path(run_dir)
    if not run_path.is_dir():
        raise FileNotFoundError(f"Run directory not found: {run_path}")

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    # Determine compression mode
    mode_map = {"gz": "w:gz", "bz2": "w:bz2", "xz": "w:xz", None: "w"}
    if compression not in mode_map:
        raise ValueError(f"Unsupported compression: {compression}")
    mode = mode_map[compression]

    files = []
    total_bytes = 0

    with tarfile.open(output, mode) as tar:
        for file_path in run_path.rglob("*"):
            if file_path.is_file():
                arcname = file_path.relative_to(run_path)
                # Prefix with run_id so extraction creates a subdirectory
                arcname = run_path.name / arcname
                tar.add(file_path, arcname=str(arcname))
                files.append(str(arcname))
                total_bytes += file_path.stat().st_size

    import datetime

    manifest = BundleManifest(
        run_id=run_path.name,
        created_at=datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        file_count=len(files),
        total_bytes=total_bytes,
        files=tuple(sorted(files)),
    )

    return manifest


def extract_bundle(
    bundle_path: str | os.PathLike[str],
    output_dir: str | os.PathLike[str],
) -> Path:
    """Extract a bundle to a directory.

    Args:
        bundle_path: Path to the bundle file
        output_dir: Directory to extract to (will be created)

    Returns:
        Path to the extracted run directory.
    """
    bundle = Path(bundle_path)
    if not bundle.is_file():
        raise FileNotFoundError(f"Bundle not found: {bundle}")

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)

    with tarfile.open(bundle, "r:*") as tar:
        tar.extractall(output)

    # Find the run directory (should be the only subdirectory)
    subdirs = [d for d in output.iterdir() if d.is_dir()]
    if len(subdirs) != 1:
        raise ValueError(f"Expected exactly one run directory in bundle, found {len(subdirs)}")

    return subdirs[0]


def verify_bundle(bundle_path: str | os.PathLike[str]) -> BundleManifest:
    """Verify a bundle and return its manifest.

    Reads the bundle without extracting to check integrity and return
    the manifest information.
    """
    bundle = Path(bundle_path)
    if not bundle.is_file():
        raise FileNotFoundError(f"Bundle not found: {bundle}")

    with tarfile.open(bundle, "r:*") as tar:
        members = tar.getmembers()
        files = [m.name for m in members if m.isfile()]
        total_bytes = sum(m.size for m in members if m.isfile())

        # Try to read manifest.json from the bundle
        manifest_data = None
        for member in members:
            if member.name.endswith("manifest.json"):
                f = tar.extractfile(member)
                if f:
                    manifest_data = json.load(f)
                break

    if manifest_data is None:
        # Construct minimal manifest from bundle contents
        import datetime

        manifest = BundleManifest(
            run_id=bundle.stem.replace(".tar", "").replace(".gz", "").replace(".bz2", "").replace(".xz", ""),
            created_at=datetime.datetime.now(datetime.timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z"),
            file_count=len(files),
            total_bytes=total_bytes,
            files=tuple(sorted(files)),
        )
    else:
        manifest = BundleManifest(
            run_id=manifest_data.get("run_id", bundle.stem),
            created_at=manifest_data.get("created_at", ""),
            file_count=len(files),
            total_bytes=total_bytes,
            files=tuple(sorted(files)),
        )

    return manifest


def iter_bundle_files(bundle_path: str | os.PathLike[str]) -> Iterator[tuple[str, bytes]]:
    """Iterate over files in a bundle without extracting.

    Yields (filename, content) tuples for each file in the bundle.
    """
    bundle = Path(bundle_path)
    if not bundle.is_file():
        raise FileNotFoundError(f"Bundle not found: {bundle}")

    with tarfile.open(bundle, "r:*") as tar:
        for member in tar:
            if member.isfile():
                f = tar.extractfile(member)
                if f:
                    content = f.read()
                    yield member.name, content


def bundle_to_json(bundle_path: str | os.PathLike[str]) -> dict[str, Any]:
    """Convert a bundle to a JSON-serializable dict for API responses.

    Returns a dict with manifest and all file contents as base64 strings.
    """
    import base64

    bundle = Path(bundle_path)
    if not bundle.is_file():
        raise FileNotFoundError(f"Bundle not found: {bundle}")

    manifest = verify_bundle(bundle)
    files = {}
    for name, content in iter_bundle_files(bundle):
        files[name] = base64.b64encode(content).decode("ascii")

    return {
        "manifest": manifest.to_dict(),
        "files": files,
    }


__all__ = [
    "BundleManifest",
    "create_bundle",
    "extract_bundle",
    "verify_bundle",
    "iter_bundle_files",
    "bundle_to_json",
]