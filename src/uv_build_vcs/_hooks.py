"""The PEP 517 and PEP 660 hooks."""

from __future__ import annotations

import errno
import os
import re
import signal
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

import uv_build

from uv_build_vcs._config import (
    fail,
    files_outside,
    folders_used,
    has_dynamic_version,
    read_config,
    read_project,
    with_static_version,
)
from uv_build_vcs._editable import repoint
from uv_build_vcs import _shadow
from uv_build_vcs._shadow import shadow_project
from uv_build_vcs._version import commit_id, refuse_tracked, resolve_version
from uv_build_vcs._version_file import locate, write_version_file

Settings = "Mapping[Any, Any] | None"


@contextmanager
def _working_directory(path: Path) -> Iterator[None]:
    before = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(before)


@contextmanager
def _clean_up_when_stopped() -> Iterator[None]:
    """A build stopped with SIGTERM, as CI and process managers stop things, still removes its temporary copy."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGTERM"):
        yield
        return
    before = signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(128 + number))
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def _longest_path(root: Path) -> int:
    longest = 0
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if name not in (".git", "node_modules", ".venv")]
        longest = max([longest, *(len(os.path.join(folder, name)) for name in files)])
    return longest - len(str(root))


def _users_name(name: str) -> str:
    """A path in the build's copy, said as the user's own file, or as a file the copy lacks."""
    copy, root = _shadow.current.get("copy"), _shadow.current.get("root")
    if not copy or os.path.normcase(os.path.abspath(name))[: len(copy)] != os.path.normcase(copy):
        return name
    inside = os.path.relpath(name, copy)
    users = os.path.normpath(os.path.join(root, inside))
    return f"{users} (as copied for the build)" if os.path.lexists(users) else f"{inside}, which the build's copy of the project does not have"


def _run(hook: Callable[..., str], output: str, config_settings: Settings, editable: bool = False) -> str:
    try:
        with _clean_up_when_stopped():
            return _build(hook, output, config_settings, editable)
    except OSError as error:
        # A file that cannot be read or written is the user's to fix, and a traceback hides which one it is.
        variable = "TEMP" if os.name == "nt" else "TMPDIR"
        hint = ""
        names = [_users_name(str(name)) for name in (error.filename, error.filename2) if name]
        message = f"{error.strerror}: {' and '.join(names)}" if names and error.strerror else str(error)
        # Past 260 characters Windows says "cannot find the path" as often as "too long".
        too_long = getattr(error, "winerror", None) == 206 or error.errno == errno.ENAMETOOLONG
        if os.name == "nt" and not too_long and (getattr(error, "winerror", None) in (2, 3) or error.errno == errno.ENOENT):
            too_long = len(tempfile.gettempdir()) + 40 + _longest_path(Path.cwd()) >= 260
        if too_long:
            hint = f". The temporary copy of the project has longer paths than the project. Point {variable} at a shorter folder"
            hint += ", or turn on long paths in Windows" if os.name == "nt" else ""
        elif error.errno == errno.ENOSPC:
            hint = (
                ". The temporary copy holds every file at the top of the project and the folders the build reads. "
                f"Point {variable} at a folder with more room"
            )
        fail(f"{message}{hint}")
        raise


def _build(hook: Callable[..., str], output: str, config_settings: Settings, editable: bool) -> str:
    """Run one uv_build hook, in a copy of the project if its version has to be filled in."""
    root = Path.cwd()
    output = os.path.abspath(output)
    document = read_project(root)
    if not has_dynamic_version(document):
        # A source archive already carries its version, so there is nothing to work out.
        return hook(output, config_settings)
    config = read_config(document)
    version = resolve_version(root, str(document["project"].get("name", "")), config)
    real_version_file = None
    if config.version_file is not None:
        # A file git tracks is real code, and the build would pack the version in its place.
        refuse_tracked(root, locate(root, config.version_file))
        if editable:
            # Python will import from the real folder, so here alone the file has to be real too.
            real_version_file = locate(root, config.version_file)

    # Before with_static_version, which edits the document.
    folders = folders_used(root, document, config)
    outside = files_outside(document)
    with shadow_project(root, with_static_version(document, version), output, folders, outside) as shadow:
        if config.version_file is not None:
            write_version_file(locate(shadow, config.version_file), version, commit_id(root))
        if real_version_file is not None:
            write_version_file(real_version_file, version, commit_id(root))
        with _working_directory(shadow):
            name = hook(output, config_settings)
        if editable:
            repoint(Path(output, name), shadow, root)
    return name


def build_sdist(sdist_directory: str, config_settings: Settings = None) -> str:
    return _run(uv_build.build_sdist, sdist_directory, config_settings)


# metadata_directory is not passed on: uv_build writes the same metadata again, from the same version.
def build_wheel(wheel_directory: str, config_settings: Settings = None, metadata_directory: str | None = None) -> str:
    return _run(uv_build.build_wheel, wheel_directory, config_settings)


def build_editable(
    wheel_directory: str, config_settings: Settings = None, metadata_directory: str | None = None
) -> str:
    return _run(uv_build.build_editable, wheel_directory, config_settings, editable=True)


def prepare_metadata_for_build_wheel(metadata_directory: str, config_settings: Settings = None) -> str:
    return _run(uv_build.prepare_metadata_for_build_wheel, metadata_directory, config_settings)


def prepare_metadata_for_build_editable(metadata_directory: str, config_settings: Settings = None) -> str:
    return _run(uv_build.prepare_metadata_for_build_editable, metadata_directory, config_settings)


def get_requires_for_build_sdist(config_settings: Settings = None) -> Sequence[str]:
    return []


def get_requires_for_build_wheel(config_settings: Settings = None) -> Sequence[str]:
    return []


def get_requires_for_build_editable(config_settings: Settings = None) -> Sequence[str]:
    return []
