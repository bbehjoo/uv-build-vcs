"""Reading pyproject.toml and writing the version into a copy of it."""

from __future__ import annotations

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
    with path.open(encoding="utf-8", newline="") as file:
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
