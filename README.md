# uv-build-vcs

Takes your package version from the git tag while you keep using uv's own build backend, `uv_build`.

`uv_build` needs a fixed `version` in `pyproject.toml`. This backend works the version out from git, hands `uv_build` a
throwaway copy of the project with that version filled in, and returns what it built. Nothing in your project changes.

## Use

In `pyproject.toml`, take out the `version = "..."` line, add `dynamic = ["version"]`, and change the two `[build-system]` lines:

```toml
[project]
name = "mypkg"
dynamic = ["version"]

[build-system]
requires = ["uv-build-vcs", "uv_build>=0.13,<0.14"]
build-backend = "uv_build_vcs"
```

Commit that, then tag the commit. A tag on a commit that differs from your files gives a development version.

```console
$ git commit -am "Take the version from git tags"
$ git tag v1.4.0
$ uv build
Successfully built dist/mypkg-1.4.0.tar.gz
Successfully built dist/mypkg-1.4.0-py3-none-any.whl
```

Your `[tool.uv.build-backend]` settings work as before. If you have any, uv warns that they are for `uv_build` while the backend is
`uv_build_vcs`. That is expected: they are passed on. Source archives carry a fixed version and
name plain `uv_build` as their backend, so whoever builds from them needs neither git nor this package.

uv keeps what it built and does not look at git again. To have `uv sync` notice new commits, tags and a version you pass in, add
this, with your package's name in the last line:

```toml
[tool.uv]
cache-keys = [
    { file = "pyproject.toml" },
    { git = { commit = true, tags = true } },
    { env = "UV_BUILD_VCS_VERSION_FOR_MYPKG" },
]
```

## Switching from another tool

Change `[build-system]` as above, take out the old tool's settings, and add these under `[tool.uv-build-vcs]`:

| Before | After |
|---|---|
| setuptools-scm or hatch-vcs without settings | Nothing to add |
| `local_scheme = "no-local-version"` | `local = false` |
| `version_scheme = "post-release"` | `version-scheme = "post"` |
| `version_file`, or `version-file` in hatch-vcs's build hook | `version-file`, with the same path |
| setuptools-scm's `tag_regex` with a group named `version` | `tag-pattern`, with the same expression |
| uv-dynamic-versioning without settings | `version-scheme = "post"` and `ignore-dirty = true` |
| uv-dynamic-versioning with `bump = true` | `ignore-dirty = true` |
| uv-dynamic-versioning with `pattern-prefix = "api-"` | `tag-prefix = "api-"`, `version-scheme = "post"` and `ignore-dirty = true` |

Each row was built with both tools on a tag, with uncommitted changes, after the tag, on a pre-release tag and after that one. The
wheels held the same files and the versions were the same up to the `+`, with one exception: after a tag, uv-dynamic-versioning without
`bump` gives `1.4.0.post3.dev0` and this gives `1.4.0.post3`.

The move to `uv_build` itself changes more than the version does:

- It looks for the package in `src/`. If yours is at the top of the project, add `module-root = ""` under `[tool.uv.build-backend]`. If
  its name differs from the project's, add `module-name`.
- The old tools put every file git tracks in the source archive. `uv_build` leaves out tests, docs and the changelog unless you name
  them, as in `source-include = ["tests/**", "docs/**"]`.
- It does not compile extensions. Stay with setuptools for those.

## Which version you get

| State | Version |
|---|---|
| On tag `v1.4.0` | `1.4.0` |
| 3 commits later | `1.4.1.dev3+g1a2b3c4` |
| On the tag, with uncommitted changes to tracked files | `1.4.1.dev0+g1a2b3c4.dirty`, and a message |
| No tag, or a shallow clone without one | An error that says what to do. Never `0.0.0` |
| A shallow clone that has a tag, not on it | A development version and a warning: a release outside the fetched history would make it too low |

After a tag it counts from the **highest** version in the commit's history, not the nearest tag, so merging back a branch with a
plain patch release, such as `1.5.1` after `1.5.0`, does not lower the version. Merging back a pre-release, post-release or dev tag, a
release with fewer parts (`1.5.1` after `1.5`), or a patch release under `version-scheme = "minor"` can give later commits a lower
development version than before the merge, as it can with setuptools-scm. Tag the merge to be sure. Of equal versions, such as a floating `v2` beside `v2.0.0`, the longer one counts. A release branch merged by squash or rebase leaves its tag outside the history, so the version counts
from the tag before it, as with setuptools-scm: tag again after such a merge. A tag that is only a long number, such as `20240115`, is not taken as a version.

### Source archives from GitHub

GitHub's tarball of a tag has no `.git`. To have it carry its version, as with setuptools-scm, add `.git_archival.txt`:

```text
node: $Format:%H$
node-date: $Format:%cI$
describe-name: $Format:%(describe:tags=true,match=*[0-9]*)$
ref-names: $Format:%D$
```

and this line to `.gitattributes`:

```text
.git_archival.txt export-subst
```

Without it, an install from such an archive fails, or quietly takes `fallback-version` if you set one. With `tag-prefix`, put the
prefix in the pattern, such as `match=api-v*`. An archive of a tagged commit gets that tag's version. An archive of any other commit,
such as GitHub's `main.zip`, counts from the nearest tag, as setuptools-scm does, because it carries no history, and says so.

## Settings

All optional, under `[tool.uv-build-vcs]`.

| Setting | Meaning |
|---|---|
| `tag-prefix` | `"api-"` reads `api-v1.2.0` and `api-1.2.0`. For several packages in one repository. |
| `tag-pattern` | A regular expression with a group named `version`, for other tag styles. It has to match the whole tag. |
| `local` | `false` drops `+g1a2b3c4`, which PyPI does not accept. |
| `version-file` | `"src/mypkg/_version.py"` puts `version`, `version_tuple` and `commit_id` in a Python file inside the package, as setuptools-scm does. It must be a file of its own that git does not track: the build writes over it, and editable installs write it in your real folder. |
| `fallback-version` | Used when git has no answer. `uv build` says so, but `uv sync` hides the message, so you may get this version without noticing. |
| `ignore-dirty` | `true` uses the tag even with uncommitted changes. uv-dynamic-versioning does this by default. |
| `version-scheme` | What comes after a tag: `"patch"` (default) gives `1.4.1.dev3`, `"minor"` gives `1.5.0.dev3`, and `"post"` gives `1.4.0.post3`, as setuptools-scm's post-release scheme does. |

`UV_BUILD_VCS_VERSION` overrides git. With several packages use `UV_BUILD_VCS_VERSION_FOR_MYPKG`, because the first one also
applies to any dependency built from source with this backend. The name is your package's name in capitals with `_` for anything
that is not a letter or a digit, so `my-pkg.sub` reads `UV_BUILD_VCS_VERSION_FOR_MY_PKG_SUB`.

## CI and Docker

In GitHub Actions, set `fetch-depth: 0` on `actions/checkout`, or tags are missing. A workflow that runs on a pushed tag gets that
tag at any depth, so a release build is right either way. A partial depth, such as 20, fetches no tags, so the build stops and says
so. With `fetch-tags: true` it builds a development version and warns that it may be too low.

A Docker build usually has no `.git`, so pass the version in. Add the `cache-keys` above, or a cached build can keep the old one.

```dockerfile
ARG VERSION
ENV UV_BUILD_VCS_VERSION_FOR_MYPKG=$VERSION
RUN uv sync --locked
```

```console
$ docker build --build-arg VERSION=1.4.0 .
```

If you do copy `.git` in, make sure `.dockerignore` leaves out no tracked files. git would count them as deleted, and the build would
be a development version.

To install only the dependencies in an earlier layer, `uv sync --locked --no-install-project` does not build your project.

## Speed

Seconds for one `uv build`, source archive and wheel, in a generated project. Median of 7 builds on Linux (WSL) with
Python 3.14 and the newest release of each tool, 17 December 2026.

| Setup | 20 files | 1,000 files |
|---|---|---|
| plain `uv_build`, fixed version | 0.01 | 0.05 |
| `uv-build-vcs` | 0.19 | 0.26 |
| pdm-backend, version from git | 0.30 | 0.48 |
| hatchling + hatch-vcs | 0.43 | 0.52 |
| hatchling + uv-dynamic-versioning | 0.48 | 0.58 |
| poetry-core + poetry-dynamic-versioning | 0.76 | 0.98 |
| setuptools + setuptools-scm | 0.95 | 1.28 |

On Windows builds take longer and times vary more. `uv-build-vcs` took between 15% and 65% less time than the hatchling setups in every
run. pdm-backend was timed there once, and was close: `uv-build-vcs` took about 10% less time than it. Larger projects were not compared
with the other tools. `python bench/compare.py` runs it on your machine.

## Limits

- Slower than plain `uv_build`, which uv runs inside itself. This one needs an isolated environment, like hatchling does, and copies
  the project: for 20,000 files on Windows a build took 30 seconds against 8.
- Only `version` can be dynamic, as with `uv_build`. Projects that make their readme at build time, or pin their own packages to
  `=={{ version }}`, need another backend.
- Code that asks the old tool for the version when it runs, such as versioningit's `get_version()` in `_version.py`, has to read
  `importlib.metadata.version()` or the `version-file` first.
- A build that is killed outright leaves its copy in the temporary folder. The next build removes copies older than a day. On
  Windows the copy's files are hard links to yours, so do not edit them.
- With a `source-include` that can match anywhere, such as `**/*.txt`, top-level `.git`, `node_modules`, virtual environments and tool
  caches are still left out. Folders you name in the settings are always packed whole.
- Uncommitted changes count for the whole repository. With several packages in one, a change in one marks the others `.dirty` too.
- Off Windows the copy is a real one, in the temporary folder: every file at the top of the project and the folders the build reads.
  A very large file there costs time, and the build stops if the temporary folder is too small. Point `TMPDIR` at a bigger one.
- On Windows without long paths turned on, the copy's paths are about 50 characters longer than yours, so a project with paths over
  some 200 characters can fail where plain `uv_build` does not. The message says so, and names your file. Point `TEMP` at a shorter folder.
- `uv build --list` works only for uv's own backend.
- git only, and Python code only, as with `uv_build`.

## About

AI tools were used to write this code. The tests run real builds and compare the result with plain `uv_build`, file by file.

## Tests

`pytest` runs real `uv build`, `uv sync`, pip and `build` runs. `TEST_UV_BUILD="uv_build==0.8.0"` picks another release.
