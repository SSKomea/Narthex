"""Keep the artifact contents needed by each completed node."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from pathlib import Path

from ..errors import SnapshotError
from .state import NodeResult


def _store_blob(run_dir: Path, content: bytes) -> str:
    digest = hashlib.sha256(content).hexdigest()
    directory = run_dir / "artifact-blobs"
    directory.mkdir(exist_ok=True)
    path = directory / digest
    if not path.exists():
        path.write_bytes(content)
    return digest


def capture_artifacts(run_dir: Path) -> dict[str, str]:
    root = run_dir / "artifacts"
    manifest = {}
    for directory, subdirectories, files in root.walk():
        for name in subdirectories + files:
            path = directory / name
            if path.is_symlink() or path.is_junction():
                raise SnapshotError(f"linked artifacts are not supported: {path}")
        for name in files:
            path = directory / name
            if not path.is_file():
                raise SnapshotError(f"artifact is not a regular file: {path}")
            manifest[path.relative_to(root).as_posix()] = _store_blob(
                run_dir, path.read_bytes()
            )
    return manifest


def inherit_artifacts(
    source: Path, destination: Path, retained: Iterable[NodeResult]
) -> None:
    """Import retained versions and restore the files at the replay point."""
    manifest: dict[str, str] = {}
    copied: set[str] = set()
    for node in retained:
        if node.artifact_manifest is None:
            # Older snapshots contain the arguments of demo writes, so those
            # files can be recovered even if a later node overwrote them.
            for action in node.actions:
                result = action.get("result")
                if not isinstance(result, dict) or not result.get("written"):
                    continue
                if action.get("tool") != "work.write":
                    raise SnapshotError(
                        f"old snapshot has no stored artifact for node {node.node_id!r}"
                    )
                args = action["args"]
                name = Path(str(args.get("path", "artifact.md"))).name
                content = str(args.get("content", "")).encode("utf-8")
                digest = _store_blob(destination, content)
                manifest[name] = digest
                copied.add(digest)
            node.artifact_manifest = dict(manifest)
            continue

        manifest = dict(node.artifact_manifest)
        for digest in set(manifest.values()) - copied:
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise SnapshotError("invalid artifact digest")
            path = source / "artifact-blobs" / digest
            if not path.is_file() or path.is_symlink():
                raise SnapshotError(f"missing stored artifact: {digest}")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != digest:
                raise SnapshotError(f"stored artifact has changed: {digest}")
            _store_blob(destination, content)
            copied.add(digest)

    for name, digest in manifest.items():
        relative = Path(name)
        if not relative.parts or relative.anchor or ".." in relative.parts or ":" in name:
            raise SnapshotError(f"invalid artifact path: {name!r}")
        target = destination / "artifacts" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((destination / "artifact-blobs" / digest).read_bytes())
