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

    def __init__(self, message: str, repository: bool = True) -> None:
        super().__init__(message)
        self.repository = repository  # False when there is no repository to tag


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
        # A source archive made by git, such as GitHub's tarball of a tag, has no .git but can carry the answer.
        try:
            archived = _from_archive(root, config)
        except NoVersion as archive_problem:
            archived, problem = None, archive_problem
        if archived is not None:
            return archived
        if config.fallback_version is not None:
            _warn(f"{problem}. Using fallback-version {config.fallback_version}")
            return _checked(config.fallback_version, "fallback-version")
        if "shallow clone" in str(problem):
            advice = f"Fetch the whole history with its tags, or set {env_names(project_name)[0]}"
        elif problem.repository:
            advice = f"Create a tag such as {config.tag_prefix or 'v'}1.0.0, or set {env_names(project_name)[0]}"
        else:
            advice = f"Build inside the git repository, or set {env_names(project_name)[0]}"
        fail(f"{problem}.\n  {advice}, or set fallback-version in [tool.uv-build-vcs].")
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
        raise NoVersion("git is not installed, so the version cannot be read from a tag", repository=False) from None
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
    try:
        _git(root, "rev-parse", "--show-toplevel")
    except NoVersion as problem:
        raise NoVersion(str(problem), repository=False) from None
    if not _succeeds(root, "rev-parse", "--verify", "HEAD"):
        raise NoVersion("the git repository has no commits yet, so commit first")
    if not _succeeds(root, "ls-files", "--error-unmatch", "pyproject.toml"):
        # A copy unpacked inside someone else's repository must not take that repository's version.
        raise NoVersion(f"{root / 'pyproject.toml'} is not tracked by the git repository around it", repository=False)

    changed = []
    if not config.ignore_dirty:
        changed = _git(root, "status", "--porcelain", "--untracked-files=no").splitlines()
    names_here = _tags(root, "--points-at", "HEAD")
    here = _highest(names_here, regex)
    if here and not changed:
        return _public(here.version, config)
    if not here:
        unusable = [name for name in names_here if regex.fullmatch(name)]
        if unusable:
            _warn(f"tag {unusable[0]} is checked out, but it is not a valid Python version, so it is ignored")

    # The highest release in this commit's history, not the nearest: after a hotfix branch is merged back,
    # the nearest tag can be older than the last release.
    last = here or _base(root, _tags(root, "--merged", "HEAD"), regex, config.version_scheme)
    if not last:
        raise NoVersion(_why_no_tag(root))
    if here:
        files = ", ".join(line.split(maxsplit=1)[-1] for line in changed[:5]) + (" and more" if len(changed) > 5 else "")
        _warn(
            f"tag {here.name} is checked out, but these files differ from it: {files}. So this is built as a "
            "development version. Commit them and tag that commit, or set ignore-dirty = true in "
            "[tool.uv-build-vcs] to use the tag anyway"
        )
    _warn_if_too_low(root, regex, last)
    distance = int(_git(root, "rev-list", "--count", f"refs/tags/{last.name}..HEAD"))
    version = next_development_version(last.version, distance, config.version_scheme)
    if Version(version) <= Version(last.version.public):
        # A dirty tree on a dev or post tag: count one on, so that it never reads as the tag.
        version = next_development_version(last.version, distance + 1, config.version_scheme)
    if config.local:
        version += "+g" + _git(root, "rev-parse", "--short", "HEAD") + (".dirty" if changed else "")
    return str(Version(version))


def _public(version: Version, config: Config) -> str:
    return str(version) if config.local else version.public


def _base(root: Path, names: list[str], regex: re.Pattern[str], scheme: str) -> Tag | None:
    """The tag to count from: the highest version, so that a merged hotfix branch does not lower it. Of equal versions,
    such as v2 and v2.0.0, the longer one, and then the nearest, so that a release tagged again counts from there."""
    tags = []
    for name in names:
        match = regex.fullmatch(name)
        if match and match["version"]:
            try:
                tags.append(Tag(Version(match["version"]), name))
            except InvalidVersion:
                pass
    if not tags:
        return None
    best = max((tag.version, len(tag.version.release)) for tag in tags)
    tied = [tag for tag in tags if (tag.version, len(tag.version.release)) == best]
    if len(tied) == 1:
        return tied[0]
    distance = {tag: int(_git(root, "rev-list", "--count", f"refs/tags/{tag.name}..HEAD")) for tag in tied}
    return min(tied, key=lambda tag: (distance[tag], -len(tag.version.release), tag.name))


def _warn_if_too_low(root: Path, regex: re.Pattern[str], last: Tag) -> None:
    """A development version counts from the highest tag in this commit's history, which a shallow clone may cut short."""
    if _git(root, "rev-parse", "--is-shallow-repository") == "true":
        _warn(
            f"this is a shallow clone, so the version counts from {last.name}, the highest tag in the history fetched. "
            "A release outside it would make this version too low. Fetch the whole history (fetch-depth: 0 in GitHub Actions)"
        )


def _from_archive(root: Path, config: Config) -> str | None:
    """The version from .git_archival.txt, as git writes it into an archive, or None if there is none to read."""
    path = root / ".git_archival.txt"
    if not path.is_file():
        return None
    fields = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        key, colon, value = line.partition(":")
        if colon:
            fields[key.strip()] = value.strip()
    regex = _tag_regex(config)
    refs = fields.get("ref-names", "")
    describe = fields.get("describe-name", "")
    filled = [value for value in (refs, describe) if value and "$Format" not in value and "%(" not in value]
    if not filled:
        return None  # a checkout, not an archive
    # Tags on this very commit first: describe prefers an annotated rc to a plain final tag beside it.
    if refs in filled:
        here = _highest([ref.strip()[len("tag:") :].strip() for ref in refs.split(",") if ref.strip().startswith("tag:")], regex)
        if here:
            return _public(here.version, config)
    if describe in filled:
        match = re.fullmatch(r"(?P<tag>.+?)(?:-(?P<distance>\d+)-g(?P<hash>[0-9a-f]+))?", describe)
        tag = _highest([match["tag"]], regex) if match else None
        if tag and (not match["distance"] or match["distance"] == "0"):
            return _public(tag.version, config)
        if tag:
            _warn(
                f"the version comes from .git_archival.txt and counts from {tag.name}, the nearest tag. An archive has no history, "
                "so a higher release merged in from another branch is not seen"
            )
            version = next_development_version(tag.version, int(match["distance"]), config.version_scheme)
            return str(Version(version + (f"+g{match['hash']}" if config.local else "")))
        name = match["tag"] if match else describe
        raise NoVersion(
            f"this is a source archive, and its .git_archival.txt names {name}, which is not a version tag of this package. "
            "With tag-prefix, write the prefix into its match pattern, such as match=api-v*",
            repository=False,
        )
    return None


def commit_id(root: Path) -> str | None:
    """The commit as setuptools_scm names it, g and a short hash, for the version file."""
    try:
        return "g" + _git(root, "rev-parse", "--short", "HEAD")
    except NoVersion:
        pass
    path = root / ".git_archival.txt"
    if path.is_file():
        node = re.search(r"^node:\s*([0-9a-f]{7,})\s*$", path.read_text(encoding="utf-8", errors="replace"), re.M)
        if node:
            return "g" + node[1][:7]
    return None


def _warn(message: str) -> None:
    print(f"uv-build-vcs: {message}", file=sys.stderr)


def _why_no_tag(root: Path) -> str:
    for name in _tags(root, "--merged", "HEAD"):
        match = re.fullmatch(r"(.*?[-_/@])v?\d+\.\d.*", name)
        if match:
            return f"no version tag found. There is a tag {name}. If it is yours, set tag-prefix = {match[1]!r}"
    if _git(root, "rev-parse", "--is-shallow-repository") == "true":
        return (
            "no version tag found, and this is a shallow clone, which usually leaves tags out "
            "(in GitHub Actions, set fetch-depth: 0 on actions/checkout)"
        )
    return "no version tag found in this commit's history"


def next_development_version(last: Version, distance: int, scheme: str = "patch") -> str:
    """`.devN` of whatever would come after `last`, so it sorts above `last` and below the next release.

    "minor" counts towards the next minor release instead of the next patch. "post" gives `last.postN` with no `.dev`,
    as setuptools_scm's post-release scheme does: it sorts above `last` and keeps `== last.*` pins satisfied.
    """
    epoch = f"{last.epoch}!" if last.epoch else ""
    release = list(last.release)
    plain = last.pre is None and last.post is None and last.dev is None
    if scheme == "post" and last.dev is None:
        pre = f"{last.pre[0]}{last.pre[1]}" if last.pre else ""
        return f"{epoch}{'.'.join(map(str, release))}{pre}.post{(last.post or 0) + distance}"
    if scheme == "minor" and plain:
        release = (release + [0])[:max(2, len(release))]
        release[1:] = [release[1] + 1] + [0] * (len(release) - 2)
        return f"{epoch}{'.'.join(map(str, release))}.dev{distance}"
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
