"""Working out the version from an environment variable or from git tags."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

from packaging.version import InvalidVersion, Version

from uv_build_vcs._config import Config, fail

ENV = "UV_BUILD_VCS_VERSION"

# git exports these to its hooks. Passed on, they would make every question below about the hook's repository,
# even when the package being built lives in another one.
HOOK_VARIABLES = {
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_PREFIX",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
}


class NoVersion(Exception):
    """Git has no answer. The message says why."""


def env_names(project_name: str) -> list[str]:
    suffix = re.sub(r"[^A-Za-z0-9]+", "_", project_name).upper()
    return [f"{ENV}_FOR_{suffix}", ENV]


def resolve_version(root: Path, project_name: str, config: Config) -> str:
    for name in env_names(project_name):
        value = os.environ.get(name, "").strip()
        if value:
            return _checked(value, name)
    try:
        return _from_git(root, config)
    except NoVersion as problem:
        if config.fallback_version is not None:
            _warn(f"{problem}. Using fallback-version {config.fallback_version}")
            return _checked(config.fallback_version, "fallback-version")
        fail(
            f"{problem}.\n  Create a tag such as {config.tag_prefix or 'v'}1.0.0, or set {ENV}, "
            "or set fallback-version in [tool.uv-build-vcs]."
        )
        raise


def _checked(version: str, source: str) -> str:
    try:
        return str(Version(version))
    except InvalidVersion:
        fail(f"{source} is {version!r}, which is not a valid Python package version")
        raise


def _git(root: Path, *args: str) -> str:
    environment = {name: value for name, value in os.environ.items() if name.upper() not in HOOK_VARIABLES}
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, env=environment, capture_output=True, encoding="utf-8", errors="replace"
        )
    except FileNotFoundError:
        raise NoVersion("git is not installed, so the version cannot be read from a tag") from None
    if result.returncode != 0:
        detail = " ".join(result.stderr.split()) or f"exit code {result.returncode}"
        raise NoVersion(f"`git {args[0]}` failed in {root}: {detail}")
    return result.stdout.strip()


def _succeeds(root: Path, *args: str) -> bool:
    try:
        _git(root, *args)
    except NoVersion:
        return False
    return True


def refuse_tracked(root: Path, file: Path) -> None:
    """Writing a file git tracks would count as an uncommitted change and alter the next version."""
    # Asked from the file's own folder, so that a submodule answers for its files.
    if _succeeds(file.parent, "ls-files", "--error-unmatch", "--", file.name):
        fail(
            f"version-file {file} is tracked by git, and a build writes over it. Name a file of its own, such as "
            "_version.py next to your code, and keep it out of git with .gitignore"
        )


def _tags(root: Path, *which: str) -> list[str]:
    # Not `git tag`: its output follows the user's column and colour settings.
    return _git(root, "for-each-ref", "--format=%(refname:strip=2)", *which, "refs/tags").splitlines()


def _tag_regex(config: Config) -> re.Pattern[str]:
    if config.tag_pattern is None:
        # Six or more digits and nothing else is a date or a build number.
        return re.compile(re.escape(config.tag_prefix or "") + r"[vV]?(?P<version>(?!\d{6,}$)\d.*)")
    try:
        regex = re.compile(config.tag_pattern)
    except re.error as error:
        fail(f"tag-pattern is not a valid regular expression: {error}")
        raise
    if "version" not in regex.groupindex:
        fail("tag-pattern needs a group named version, for example ^release-(?P<version>.+)$")
    return regex


class Tag(NamedTuple):
    version: Version
    name: str


def _highest(names: list[str], regex: re.Pattern[str]) -> Tag | None:
    found = []
    for name in names:
        match = regex.fullmatch(name)
        if match and match["version"]:
            try:
                found.append(Tag(Version(match["version"]), name))
            except InvalidVersion:
                pass
    # v2 and v2.0.0 are equal as versions. The longer one says more about what comes next.
    return max(found, key=lambda tag: (tag.version, len(tag.version.release)), default=None)


def _from_git(root: Path, config: Config) -> str:
    regex = _tag_regex(config)
    _git(root, "rev-parse", "--show-toplevel")
    if not _succeeds(root, "rev-parse", "--verify", "HEAD"):
        raise NoVersion("the git repository has no commits yet, so commit first")
    if not _succeeds(root, "ls-files", "--error-unmatch", "pyproject.toml"):
        # A copy unpacked inside someone else's repository must not take that repository's version.
        raise NoVersion(f"{root / 'pyproject.toml'} is not tracked by the git repository around it")

    changed = []
    if not config.ignore_dirty:
        changed = _git(root, "status", "--porcelain", "--untracked-files=no").splitlines()
    names_here = _tags(root, "--points-at", "HEAD")
    here = _highest(names_here, regex)
    if here and not changed:
        return str(here.version)
    if not here:
        unusable = [name for name in names_here if regex.fullmatch(name)]
        if unusable:
            _warn(f"tag {unusable[0]} is checked out, but it is not a valid Python version, so it is ignored")

    # The highest release in this commit's history, not the nearest: after a hotfix branch is merged back,
    # the nearest tag can be older than the last release.
    last = here or _highest(_tags(root, "--merged", "HEAD"), regex)
    if not last:
        raise NoVersion(_why_no_tag(root))
    if here:
        files = ", ".join(line.split(maxsplit=1)[-1] for line in changed[:5]) + (" and more" if len(changed) > 5 else "")
        _warn(
            f"tag {here.name} is checked out, but these files differ from it: {files}. So this is built as a "
            "development version. Commit them and tag that commit, or set ignore-dirty = true in "
            "[tool.uv-build-vcs] to use the tag anyway"
        )
    distance = int(_git(root, "rev-list", "--count", f"refs/tags/{last.name}..HEAD"))
    version = next_development_version(last.version, distance)
    if config.local:
        version += "+g" + _git(root, "rev-parse", "--short", "HEAD") + (".dirty" if changed else "")
    return str(Version(version))


def _warn(message: str) -> None:
    print(f"uv-build-vcs: {message}", file=sys.stderr)


def _why_no_tag(root: Path) -> str:
    if _git(root, "rev-parse", "--is-shallow-repository") == "true":
        return (
            "no version tag found, and this is a shallow clone, which usually leaves tags out "
            "(in GitHub Actions, set fetch-depth: 0 on actions/checkout)"
        )
    for name in _tags(root, "--merged", "HEAD"):
        match = re.fullmatch(r"(.*?[-_/@])v?\d+\.\d.*", name)
        if match:
            return f"no version tag found. There is a tag {name}. If it is yours, set tag-prefix = {match[1]!r}"
    return "no version tag found in this commit's history"


def next_development_version(last: Version, distance: int) -> str:
    """`.devN` of whatever would come after `last`, so it sorts above `last` and below the next release."""
    epoch = f"{last.epoch}!" if last.epoch else ""
    release = list(last.release)
    stage = f"{last.pre[0]}{last.pre[1]}" if last.pre else ""
    if last.dev is not None:
        # Already a development version: keep counting from it.
        distance += last.dev
        stage += f".post{last.post}" if last.post is not None else ""
    elif last.post is not None:
        stage += f".post{last.post + 1}"
    elif last.pre:
        stage = f"{last.pre[0]}{last.pre[1] + 1}"
    else:
        release[-1] += 1
    return f"{epoch}{'.'.join(map(str, release))}{stage}.dev{distance}"
