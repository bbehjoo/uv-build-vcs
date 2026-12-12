"""Writing the version into a Python file, with the names setuptools_scm and hatch-vcs users import."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from packaging.version import Version

from uv_build_vcs._config import fail


def locate(root: Path, relative: str) -> Path:
    """The real path of the version file, which must stay inside `root` even when links are followed."""
    target = Path(os.path.normpath(root / relative))
    if root not in target.parents or target.suffix != ".py":
        fail(f"version-file must be a .py file inside the project, not {relative!r}")
    if target.is_dir():
        fail(f"version-file is {relative!r}, which is a folder")
    if not target.parent.is_dir():
        fail(f"version-file is {relative!r}, but the folder {target.parent.name!r} does not exist")
    parent, real_root = Path(os.path.realpath(target.parent)), Path(os.path.realpath(root))
    if real_root != parent and real_root not in parent.parents:
        fail(f"version-file is {relative!r}, but a link in that path leads out of the project")
    return parent / target.name


def write_version_file(target: Path, version: str, commit: str | None = None) -> None:
    parsed = Version(version)
    # The same parts, in the same order, as setuptools_scm writes.
    parts: list[int | str] = list(parsed.release)
    if parsed.epoch:
        parts.insert(0, f"{parsed.epoch}!")
    if parsed.pre is not None:
        parts.append(f"{parsed.pre[0]}{parsed.pre[1]}")
    if parsed.post is not None:
        parts.append(f"post{parsed.post}")
    if parsed.dev is not None:
        parts.append(f"dev{parsed.dev}")
    if parsed.local is not None:
        parts.append(parsed.local)
    text = (
        "# Written by uv-build-vcs at build time. Do not edit, and keep it out of git.\n"
        f"__version__ = version = {version!r}\n"
        f"__version_tuple__ = version_tuple = {tuple(parts)!r}\n"
        f"__commit_id__ = commit_id = {commit!r}\n"
    ).encode()
    if target.is_file() and target.read_bytes() == text:
        return
    # A new file swapped in, never a write in place: in the copy, the old one is a hard link to the real file.
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".version-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(text)
        os.chmod(temporary, 0o644)
        if target.is_file() and not os.access(target, os.W_OK):
            # Windows does not replace a read-only file. This one is ours: an earlier build wrote it.
            os.chmod(target, 0o644)
        os.replace(temporary, target)
    except BaseException:
        os.unlink(temporary)
        raise
