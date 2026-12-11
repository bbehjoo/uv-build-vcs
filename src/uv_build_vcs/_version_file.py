"""Writing the version into a Python file, with the names setuptools_scm and hatch-vcs users import."""

from __future__ import annotations

import os
from pathlib import Path

from packaging.version import Version

from uv_build_vcs._config import fail


def write_version_file(root: Path, relative: str, version: str) -> None:
    target = Path(os.path.normpath(root / relative))
    if root not in target.parents or target.suffix != ".py":
        fail(f"version-file must be a .py file inside the project, not {relative!r}")
    if not target.parent.is_dir():
        fail(f"version-file is {relative!r}, but the folder {target.parent.name!r} does not exist")
    parsed = Version(version)
    parts: list[int | str] = list(parsed.release)
    if parsed.dev is not None:
        parts.append(f"dev{parsed.dev}")
    if parsed.local is not None:
        parts.append(parsed.local)
    text = (
        "# Written by uv-build-vcs at build time. Do not edit, and keep it out of git.\n"
        f"__version__ = version = {version!r}\n"
        f"__version_tuple__ = version_tuple = {tuple(parts)!r}\n"
    )
    if target.exists() and target.read_text(encoding="utf-8") == text:
        return
    # A new file swapped in: in the copy, the old one is a hard link to the real file.
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, target)
