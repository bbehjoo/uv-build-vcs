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


_TYPES = {"local": bool, "ignore-dirty": bool}


def read_project(root: Path):
    path = root / "pyproject.toml"
    # utf-8-sig, because some Windows editors put a byte order mark in front.
    with path.open(encoding="utf-8-sig", newline="") as file:
        text = file.read()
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


def read_config(document) -> Config:
    table = document.get("tool", {}).get("uv-build-vcs", {})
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
    return tomlkit.dumps(document)


def _use_plain_uv_build(document) -> None:
    # Once the version is fixed this backend has nothing left to do, so whoever builds from the source archive does
    # not need it. It also stops uv_build warning that its settings are there but another backend is named.
    build = document.get("build-system")
    if build is None or build.get("build-backend") != "uv_build_vcs" or "backend-path" in build:
        return
    build["build-backend"] = "uv_build"
    requires = build.get("requires", [])
    for text in [text for text in requires if _package(text) == "uv-build-vcs"]:
        requires.remove(text)
    if not any(_package(text) == "uv-build" for text in requires):
        major, minor = Version(metadata.version("uv_build")).release[:2]
        requires.append(f"uv_build>={major}.{minor},<{major}.{minor + 1}")


def _package(requirement: str) -> str:
    return canonicalize_name(re.split(r"[^A-Za-z0-9._-]", requirement.strip(), maxsplit=1)[0])


def folders_used(root: Path, document, config: Config) -> set[str] | None:
    """The top-level folders uv_build can read from under these settings, or None if it could be any of them."""
    project = document["project"]
    backend = document.get("tool", {}).get("uv", {}).get("build-backend", {})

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


def readme_outside(document) -> str:
    """The README's path if it lies above the project, as in a repository with one README for several packages."""
    path = os.path.normpath(_readme(document) or ".")
    return path if path.split(os.sep)[0] == os.pardir else ""


def _readme(document) -> str:
    readme = document["project"].get("readme", "")
    return str(readme if isinstance(readme, str) else readme.get("file", ""))


def _top(path: str) -> str:
    parts = [part for part in re.split(r"[/\\]+", str(path)) if part not in ("", ".")]
    return parts[0] if parts else ""
