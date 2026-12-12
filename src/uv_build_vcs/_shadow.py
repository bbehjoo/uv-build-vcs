"""A throwaway copy of the project with a different pyproject.toml. Hard links on Windows, real copies elsewhere."""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

# At the top of a project these are never packed on purpose, and often huge. A folder that the settings name is
# always copied whole, whatever it is called and whatever is in it.
NOT_PACKED = {".git", ".hg", ".svn", ".jj", "node_modules", "__pycache__", ".tox", ".nox"}


def name_key(name: str) -> str:
    """Equal for names that some file system or uv_build's own name rules would take as the same folder."""
    return re.sub(r"[-_.]+", "-", name).casefold()


def is_folder(entry: os.DirEntry) -> bool:
    """False as well for a link that goes round in circles or leads somewhere we may not look."""
    try:
        return entry.is_dir()
    except OSError:
        return False


class _Mirror:
    def __init__(self, root: str, shadow: str, leave_out: list[str]) -> None:
        self.root, self.shadow = root, shadow
        self.real_root = os.path.realpath(root)
        self.leave_out = {os.path.normcase(os.path.abspath(path)) for path in leave_out}
        self.wanted: set[str] = set()
        self.done: set[str] = set()
        self.links: list[tuple[str, str, str]] = []

    def run(self, folders: set[str] | None) -> None:
        if folders is not None:
            self.wanted = {name_key(name) for name in folders}
        # A link inside a copied folder can lead to another folder of the project, which is then needed as well.
        while True:
            before = len(self.wanted)
            self._top_level(everything=folders is None)
            if len(self.wanted) == before:
                break
        # Last, because Windows cannot make a junction to a folder that is not there yet.
        for goal, destination, target in self.links:
            _make_link(goal, destination, target)

    def _top_level(self, everything: bool) -> None:
        with os.scandir(self.root) as entries:
            for entry in sorted(entries, key=lambda entry: entry.name):
                if entry.name in self.done:
                    continue
                if is_folder(entry) and name_key(entry.name) not in self.wanted:
                    if not everything or _not_packed(entry):
                        continue
                self.done.add(entry.name)
                try:
                    self._place(entry, os.path.join(self.shadow, entry.name))
                except PermissionError:
                    # Often a file that has nothing to do with the package. If it has, uv_build says it is missing.
                    if is_folder(entry):
                        raise

    def _folder(self, source: str, target: str) -> None:
        os.mkdir(target)
        with os.scandir(source) as entries:
            for entry in entries:
                self._place(entry, os.path.join(target, entry.name))

    def _place(self, entry: os.DirEntry, target: str) -> None:
        if os.path.normcase(os.path.abspath(entry.path)) in self.leave_out:
            return
        if _is_link(entry):
            self._link(entry, target)
        elif is_folder(entry):
            self._folder(entry.path, target)
        elif entry.is_file():
            _place_file(entry.path, target)

    def _link(self, entry: os.DirEntry, target: str) -> None:
        """Keep a link a link, because uv_build treats links and folders differently."""
        goal = os.path.realpath(entry.path)
        if not is_folder(entry):
            self.links.append((goal, goal, target))
            return
        inside = os.path.relpath(goal, self.real_root) if _same_drive(goal, self.real_root) else os.pardir
        if inside != os.curdir and inside.split(os.sep)[0] != os.pardir:
            self.wanted.add(name_key(inside.split(os.sep)[0]))
            destination = os.path.join(self.shadow, inside)
        else:
            destination = goal
        self.links.append((goal, destination, target))


def _make_link(goal: str, destination: str, target: str) -> None:
    """Link `target` to `destination`, which is the copy of `goal` or `goal` itself."""
    to_folder = os.path.isdir(goal)
    try:
        os.symlink(destination, target, target_is_directory=to_folder)
    except OSError:
        # Windows without the right to make symbolic links.
        if not os.path.exists(destination):
            return
        if to_folder:
            import _winapi

            _winapi.CreateJunction(destination, target)
        else:
            _place_file(goal, target)


def _not_packed(entry: os.DirEntry) -> bool:
    # The marker files mean a virtual environment or a tool's cache, whatever the folder is called.
    return entry.name in NOT_PACKED or any(
        os.path.exists(os.path.join(entry.path, marker)) for marker in ("pyvenv.cfg", "CACHEDIR.TAG")
    )


def _is_link(entry: os.DirEntry) -> bool:
    if entry.is_symlink():
        return True
    # Junctions on Windows. DirEntry.is_junction needs Python 3.12.
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    return tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def _same_drive(one: str, other: str) -> bool:
    return os.path.splitdrive(one)[0].lower() == os.path.splitdrive(other)[0].lower()


def _place_file(source: str, target: str) -> None:
    if os.name != "nt":
        # No hard links here: making and removing one moves the real file's change time, and uv and git both take
        # that for an edit. uv would then build the project again on every sync.
        shutil.copy2(source, target)
        return
    # A read-only file is copied: deleting a hard link to it on Windows would clear the flag on the original.
    if os.access(source, os.W_OK):
        try:
            os.link(source, target)
            return
        except OSError:
            pass
    shutil.copy2(source, target)
    os.chmod(target, os.stat(target).st_mode | stat.S_IWUSR)


STALE_AFTER = 24 * 60 * 60  # seconds: no build takes a day, even on a laptop that slept, so such a copy was left by a killed one

# The copy being built, so that an error can name the user's file instead.
current: dict[str, str] = {}


def _remove_stale(folder: str, prefix: str) -> None:
    """Copies left by builds that were killed outright, which no cleanup handler can catch."""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    now = time.time()
    for entry in entries:
        try:
            if entry.name.startswith(prefix) and entry.is_dir(follow_symlinks=False) and now - entry.stat().st_mtime > STALE_AFTER:
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError:
            pass


def _temporary_folder(root: Path, output: str) -> str:
    """In the usual place, or next to the output if only that is on the project's drive, where hard links work."""
    prefix = ".uv-build-vcs-"
    _remove_stale(tempfile.gettempdir(), prefix)
    if os.name == "nt":
        device = os.stat(root).st_dev
        elsewhere = os.stat(tempfile.gettempdir()).st_dev != device
        if elsewhere and os.path.isdir(output) and os.stat(output).st_dev == device:
            _remove_stale(output, prefix)
            return tempfile.mkdtemp(prefix=prefix, dir=output)
    return tempfile.mkdtemp(prefix=prefix)


@contextmanager
def shadow_project(
    root: Path, pyproject: str, output: str, folders: set[str] | None = None, outside: Sequence[str] = ()
) -> Iterator[Path]:
    """Yield a copy of `root` holding `pyproject` as its pyproject.toml.

    `output` is left out, and so are top-level folders missing from `folders`, unless that is None. `outside` are
    relative paths to files above the project, such as ../README.md, to put in the same place relative to the copy.
    """
    temporary = os.path.realpath(_temporary_folder(root, output))
    try:
        above = max((os.path.normpath(path).split(os.sep).count(os.pardir) for path in outside), default=0)
        # Keep the folder name: it shows up in uv_build's messages.
        shadow = os.path.join(temporary, *["up"] * above, root.name or "project")
        os.makedirs(shadow)
        current.update(copy=shadow, root=str(root))
        _Mirror(str(root), shadow, [output, temporary]).run(folders)
        for path in outside:
            copy = os.path.normpath(os.path.join(shadow, path))
            # Not there already: "../x/README.md" from a project folder called x is the project's own file.
            if os.path.isfile(root / path) and not os.path.lexists(copy):
                os.makedirs(os.path.dirname(copy), exist_ok=True)
                shutil.copyfile(root / path, copy)
        target = os.path.join(shadow, "pyproject.toml")
        # Unlink first: writing through a hard link would change the real file.
        os.unlink(target)
        with open(target, "w", encoding="utf-8", newline="") as file:
            file.write(pyproject)
        yield Path(shadow)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
