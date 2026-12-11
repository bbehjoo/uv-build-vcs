"""A throwaway copy of the project with a different pyproject.toml, made of hard links where possible."""

from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

# Never part of a package, and often huge.
SKIP = {".git", ".hg", ".svn", ".jj", "node_modules", "__pycache__", ".tox", ".nox"}


def _skip_dir(entry: os.DirEntry, skip_paths: set[str]) -> bool:
    if entry.name in SKIP or os.path.normcase(os.path.abspath(entry.path)) in skip_paths:
        return True
    # Virtual environments and tool caches, whatever they are called.
    return any(os.path.exists(os.path.join(entry.path, marker)) for marker in ("pyvenv.cfg", "CACHEDIR.TAG"))


def _place_file(source: str, target: str) -> None:
    # A read-only file is copied: deleting a hard link to it on Windows would clear the flag on the original.
    if os.access(source, os.W_OK) and not os.path.islink(source):
        try:
            os.link(source, target)
            return
        except OSError:
            pass
    shutil.copy2(source, target)
    os.chmod(target, os.stat(target).st_mode | 0o200)


def _mirror(source: str, target: str, skip_paths: set[str], only: set[str] | None = None) -> None:
    with os.scandir(source) as entries:
        for entry in entries:
            if only is not None and entry.name not in only and entry.is_dir():
                continue
            destination = os.path.join(target, entry.name)
            if entry.is_symlink() and not os.path.exists(entry.path):
                continue
            if entry.is_dir(follow_symlinks=False):
                if not _skip_dir(entry, skip_paths):
                    os.mkdir(destination)
                    _mirror(entry.path, destination, skip_paths)
            elif entry.is_symlink() and entry.is_dir():
                _link_dir(os.path.realpath(entry.path), destination)
            elif entry.is_file():
                _place_file(entry.path, destination)


def _link_dir(source: str, target: str) -> None:
    try:
        os.symlink(source, target, target_is_directory=True)
    except OSError:
        import _winapi

        _winapi.CreateJunction(source, target)


@contextmanager
def shadow_project(root: Path, pyproject: str, output: str, folders: set[str] | None = None) -> Iterator[Path]:
    """Yield a copy of `root` holding `pyproject` as its pyproject.toml.

    `output` is left out, and so are top-level folders missing from `folders`, unless that is None.
    """
    temporary = tempfile.mkdtemp(prefix="uv-build-vcs-")
    # Keep the folder name: it shows up in uv_build's messages.
    shadow = os.path.join(os.path.realpath(temporary), root.name or "project")
    try:
        os.mkdir(shadow)
        skip_paths = {os.path.normcase(os.path.abspath(output)), os.path.normcase(os.path.abspath(temporary))}
        _mirror(str(root), shadow, skip_paths, folders)
        target = os.path.join(shadow, "pyproject.toml")
        # Unlink first: writing through a hard link would change the real file.
        os.unlink(target)
        with open(target, "w", encoding="utf-8", newline="") as file:
            file.write(pyproject)
        yield Path(shadow)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
