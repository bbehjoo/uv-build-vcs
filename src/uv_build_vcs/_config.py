"""Reading pyproject.toml and writing the version into a copy of it."""

from __future__ import annotations

import fnmatch
import os
import re
import sys
from dataclasses import dataclass, fields
from importlib import metadata
from pathlib import Path
from typing import Mapping

import tomlkit
from packaging.utils import canonicalize_name
from packaging.version import Version
from tomlkit.exceptions import TOMLKitError

from uv_build_vcs._shadow import is_folder, name_key


def fail(message: str) -> None:
    """Stop the build with a readable message in place of a traceback."""
    print(f"uv-build-vcs: {message}", file=sys.stderr)
    raise SystemExit(1)


@dataclass(frozen=True)
class Config:
    tag_prefix: str | None = None
    tag_pattern: str | None = None
    fallback_version: str | None = None
    version_file: str | None = None
    local: bool = True
    ignore_dirty: bool = False
    version_scheme: str = "patch"


_TYPES = {"local": bool, "ignore-dirty": bool}


def read_project(root: Path):
    path = root / "pyproject.toml"
    # utf-8-sig, because some Windows editors put a byte order mark in front.
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            text = file.read()
    except UnicodeDecodeError:
        fail(f"{path} is not saved as UTF-8")
        raise
    try:
        document = tomlkit.parse(text)
    except TOMLKitError as error:
        fail(f"{path} is not valid TOML: {error}")
        raise
    if not isinstance(document.get("project"), Mapping):
        fail(f"{path} has no [project] table")
    if not isinstance(document["project"].get("dynamic", []), list):
        fail('project.dynamic must be a list, for example dynamic = ["version"]')
    return document


def has_dynamic_version(document) -> bool:
    return "version" in document["project"].get("dynamic", [])


def _table(value) -> Mapping:
    """The value if it is a table. Anything else is left for uv_build to complain about, which it does well."""
    return value if isinstance(value, Mapping) else {}


def read_config(document) -> Config:
    table = _table(document.get("tool")).get("uv-build-vcs", {})
    if not isinstance(table, Mapping):
        fail("[tool.uv-build-vcs] must be a table of settings")
    known = {field.name.replace("_", "-") for field in fields(Config)}
    values = {}
    for key, value in table.items():
        if key not in known:
            fail(f"unknown setting {key!r} in [tool.uv-build-vcs]. Known settings: {', '.join(sorted(known))}")
        expected = _TYPES.get(key, str)
        if not isinstance(value, expected):
            fail(f"{key!r} in [tool.uv-build-vcs] must be a {'true or false value' if expected is bool else 'string'}")
        values[key.replace("-", "_")] = bool(value) if expected is bool else str(value)
    config = Config(**values)
    if config.version_scheme not in ("patch", "minor", "post"):
        fail('version-scheme in [tool.uv-build-vcs] must be "patch", "minor" or "post"')
    if config.tag_prefix is not None and config.tag_pattern is not None:
        fail("set tag-prefix or tag-pattern in [tool.uv-build-vcs], not both")
    return config


def with_static_version(document, version: str) -> str:
    """The pyproject.toml of an ordinary uv_build project with this version: what the archives are made from."""
    project = document["project"]
    if "version" in project:
        fail("project.version is set and is also listed in project.dynamic. Remove one of them")
    dynamic = project["dynamic"]
    while "version" in dynamic:
        dynamic.remove("version")
    if not dynamic:
        del project["dynamic"]
    project["version"] = version
    _use_plain_uv_build(document)
    text = tomlkit.dumps(document)
    # The lines added here end as the rest of the file does.
    return re.sub(r"(?<!\r)\n", "\r\n", text) if text.count("\r\n") * 2 > text.count("\n") else text


def _use_plain_uv_build(document) -> None:
    # Once the version is fixed this backend has nothing left to do, so whoever builds from the source archive does
    # not need it. It also stops uv_build warning that its settings are there but another backend is named.
    build = _table(document.get("build-system"))
    requires = build.get("requires", [])
    if build.get("build-backend") != "uv_build_vcs" or "backend-path" in build or not isinstance(requires, list):
        return
    build["build-backend"] = "uv_build"
    for text in [text for text in requires if isinstance(text, str) and _package(text) == "uv-build-vcs"]:
        requires.remove(text)
    if not any(isinstance(text, str) and _package(text) == "uv-build" for text in requires):
        major, minor = Version(metadata.version("uv_build")).release[:2]
        requires.append(f"uv_build>={major}.{minor},<{major}.{minor + 1}")


def _package(requirement: str) -> str:
    return canonicalize_name(re.split(r"[^A-Za-z0-9._-]", requirement.strip(), maxsplit=1)[0])


def folders_used(root: Path, document, config: Config) -> set[str] | None:
    """The top-level folders uv_build can read from under these settings, or None if it could be any of them."""
    try:
        return _folders_used(root, document, config)
    except (AttributeError, TypeError, ValueError):
        # A setting of the wrong kind. Copy everything, and uv_build says which one it is.
        return None


def _folders_used(root: Path, document, config: Config) -> set[str] | None:
    project = document["project"]
    backend = _table(_table(_table(document.get("tool")).get("uv")).get("build-backend"))

    module_root = _top(backend.get("module-root", "src"))
    if module_root:
        modules = {module_root}
    else:
        names = backend.get("module-name", project.get("name", ""))
        names = [names] if isinstance(names, str) else list(names)
        # A dot is a folder separator in module-name, and a name separator in project.name.
        modules = {part for name in names for part in (name, name.split(".")[0])}
    present = [entry.name for entry in os.scandir(root) if is_folder(entry)]
    if not {name_key(name) for name in present} & {name_key(name) for name in modules}:
        return None

    includes = []
    for pattern in backend.get("source-include", []):
        # Without a slash it only matches names at the top: files, which are always copied, and perhaps folders.
        includes += [pattern] if "/" in pattern else [name for name in present if fnmatch.fnmatch(name, pattern)]
    # A licence pattern without a slash, such as LICENSE*, only matches files at the top, which are always copied.
    licences = [pattern for pattern in project.get("license-files", []) if "/" in pattern]
    if any(re.search(r"[*?\[{]", _top(pattern)) for pattern in [*includes, *licences]):
        return None
    licence = project.get("license", "")
    paths = [
        config.version_file or "",
        _readme(document),
        "" if isinstance(licence, str) else licence.get("file", ""),
        *backend.get("data", {}).values(),
        *includes,
        *licences,
    ]
    return modules | {_top(path) for path in paths}


def files_outside(document) -> list[str]:
    """The README and the licence if they lie above the project, as in a repository with one of each for several packages."""
    licence = document["project"].get("license")
    named = [_readme(document), licence.get("file") if isinstance(licence, Mapping) else None]
    paths = [os.path.normpath(path) for path in named if isinstance(path, str) and path]
    return [path for path in paths if path.split(os.sep)[0] == os.pardir]


def _readme(document) -> str:
    readme = document["project"].get("readme", "")
    if isinstance(readme, Mapping):
        readme = readme.get("file", "")
    return readme if isinstance(readme, str) else ""


def _top(path: str) -> str:
    parts = [part for part in re.split(r"[/\\]+", str(path)) if part not in ("", ".")]
    return parts[0] if parts else ""
