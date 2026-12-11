"""Reading pyproject.toml and writing the version into a copy of it."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, fields
from pathlib import Path

import tomlkit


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
        document = tomlkit.parse(file.read())
    if "project" not in document:
        fail(f"{path} has no [project] table")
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
    """The same pyproject.toml text with `version` fixed and taken out of `dynamic`."""
    project = document["project"]
    if "version" in project:
        fail("project.version is set and is also listed in project.dynamic. Remove one of them")
    dynamic = project["dynamic"]
    while "version" in dynamic:
        dynamic.remove("version")
    if not dynamic:
        del project["dynamic"]
    project["version"] = version
    return tomlkit.dumps(document)


def folders_used(root: Path, document, config: Config) -> set[str] | None:
    """The top-level folders uv_build can read from under these settings, or None if it could be any of them."""
    project = document["project"]
    backend = document.get("tool", {}).get("uv", {}).get("build-backend", {})
    paths = [config.version_file or ""]

    module_root = backend.get("module-root", "src")
    if module_root:
        paths.append(module_root)
    else:
        names = backend.get("module-name", project.get("name", ""))
        names = [names] if isinstance(names, str) else list(names)
        paths += [name.split(".")[0] for name in names] + [re.sub(r"[-.]+", "_", name) for name in names]
    if not any((root / _top(path)).is_dir() for path in paths[1:]):
        return None

    readme = project.get("readme", "")
    paths.append(readme if isinstance(readme, str) else readme.get("file", ""))
    licence = project.get("license", "")
    paths.append("" if isinstance(licence, str) else licence.get("file", ""))
    paths += backend.get("data", {}).values()

    includes = list(backend.get("source-include", []))
    # A licence pattern without a slash, such as LICENSE*, only matches files at the top, which are always copied.
    licences = [pattern for pattern in project.get("license-files", []) if "/" in pattern]
    if any(re.search(r"[*?\[{]", _top(pattern)) for pattern in [*includes, *licences]):
        return None
    return {_top(path) for path in [*paths, *includes, *licences]}


def _top(path: str) -> str:
    parts = [part for part in re.split(r"[/\\]+", str(path)) if part not in ("", ".")]
    return parts[0] if parts else ""
