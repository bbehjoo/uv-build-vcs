"""Working out the version from an environment variable or from git tags."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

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
            print(f"uv-build-vcs: {problem}. Using fallback-version {config.fallback_version}", file=sys.stderr)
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


def refuse_tracked(root: Path, version_file: str) -> None:
    """Writing a file git tracks would count as an uncommitted change and alter the next version."""
    if _succeeds(root, "ls-files", "--error-unmatch", "--", version_file):
        fail(f"version-file {version_file} is tracked by git. Run `git rm --cached {version_file}` and add it to .gitignore")


def _tags(root: Path, *which: str) -> list[str]:
    # Not `git tag`: its output follows the user's column and colour settings.
    return _git(root, "for-each-ref", "--format=%(refname:strip=2)", *which, "refs/tags").splitlines()


def _tag_regex(config: Config) -> re.Pattern[str]:
    if config.tag_pattern is None:
        return re.compile(re.escape(config.tag_prefix or "") + r"v?(?P<version>\d.*)")
    try:
        regex = re.compile(config.tag_pattern)
    except re.error as error:
        fail(f"tag-pattern is not a valid regular expression: {error}")
        raise
    if "version" not in regex.groupindex:
        fail("tag-pattern needs a group named version, for example ^release-(?P<version>.+)$")
    return regex


def _versions(tags: list[str], regex: re.Pattern[str]) -> dict[Version, str]:
    found = {}
    for tag in tags:
        match = regex.fullmatch(tag)
        if match:
            try:
                found[Version(match["version"])] = tag
            except InvalidVersion:
                pass
    return found


def _from_git(root: Path, config: Config) -> str:
    regex = _tag_regex(config)
    _git(root, "rev-parse", "--show-toplevel")
    if not _succeeds(root, "rev-parse", "--verify", "HEAD"):
        raise NoVersion("the git repository has no commits yet")
    if _succeeds(root, "check-ignore", "-q", "pyproject.toml"):
        # A copy unpacked inside someone else's repository must not take that repository's version.
        raise NoVersion(f"{root / 'pyproject.toml'} is ignored by the git repository around it")

    changed = not config.ignore_dirty and bool(_git(root, "status", "--porcelain", "--untracked-files=no"))
    here = _versions(_tags(root, "--points-at", "HEAD"), regex)
    if here and not changed:
        return str(max(here))

    # The highest release in this commit's history, not the nearest: after a hotfix branch is merged back,
    # the nearest tag can be older than the last release.
    reachable = here or _versions(_tags(root, "--merged", "HEAD"), regex)
    if not reachable:
        if _git(root, "rev-parse", "--is-shallow-repository") == "true":
            raise NoVersion(
                "no version tag found, and this is a shallow clone, which usually leaves tags out "
                "(in GitHub Actions, set fetch-depth: 0 on actions/checkout)"
            )
        raise NoVersion("no version tag found in this commit's history")
    last = max(reachable)
    tag = reachable[last]
    if here:
        print(
            f"uv-build-vcs: tag {tag} is checked out, but tracked files have uncommitted changes, so this is built "
            "as a development version. Set ignore-dirty = true in [tool.uv-build-vcs] to use the tag anyway",
            file=sys.stderr,
        )
    distance = int(_git(root, "rev-list", "--count", f"refs/tags/{tag}..HEAD"))
    version = next_development_version(last, distance)
    if config.local:
        version += "+g" + _git(root, "rev-parse", "--short", "HEAD") + (".dirty" if changed else "")
    return str(Version(version))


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
