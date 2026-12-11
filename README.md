# uv-build-vcs (local test build, name not final)

Takes your package version from the git tag while you keep using uv's own build backend, `uv_build`.

`uv_build` needs a fixed `version` in `pyproject.toml`. This backend works the version out from git, hands `uv_build` a
throwaway copy of the project with that version filled in, and returns what it built. Nothing in your project changes.

## Use

```toml
[project]
name = "mypkg"
dynamic = ["version"]

[build-system]
requires = ["uv-build-vcs", "uv_build>=0.13,<0.14"]
build-backend = "uv_build_vcs"
```

```console
$ git tag v1.4.0
$ uv build
Successfully built dist/mypkg-1.4.0.tar.gz
Successfully built dist/mypkg-1.4.0-py3-none-any.whl
```

Your `[tool.uv.build-backend]` settings work as before. Source archives carry a fixed version, so they build without git.

To have `uv sync` notice new commits and tags, add:

```toml
[tool.uv]
cache-keys = [{ file = "pyproject.toml" }, { git = { commit = true, tags = true } }]
```

## Which version you get

| State | Version |
|---|---|
| On tag `v1.4.0` | `1.4.0` |
| 3 commits later | `1.4.1.dev3+g1a2b3c4` |
| On the tag, with uncommitted changes to tracked files | `1.4.1.dev0+g1a2b3c4.dirty`, and a message |
| No tag, or a shallow clone without one | An error that says what to do. Never `0.0.0` |

After a tag it counts from the **highest** version in the commit's history, not the nearest tag, so merging a hotfix branch
back does not lower the version.

## Settings

All optional, under `[tool.uv-build-vcs]`.

| Setting | Meaning |
|---|---|
| `tag-prefix` | `"api-"` reads `api-v1.2.0` and `api-1.2.0`. For several packages in one repository. |
| `tag-pattern` | A regular expression with a group named `version`, for other tag styles. |
| `local` | `false` drops `+g1a2b3c4`, which PyPI does not accept. |
| `version-file` | `"src/mypkg/_version.py"` puts the version in a Python file inside the package. Editable installs write it in your real folder, so keep it out of git. |
| `fallback-version` | Used when git has no answer. |
| `ignore-dirty` | `true` uses the tag even with uncommitted changes. |

`UV_BUILD_VCS_VERSION` overrides git. With several packages use `UV_BUILD_VCS_VERSION_FOR_MYPKG`, because the first one also
applies to any dependency built from source with this backend.

## CI and Docker

In GitHub Actions, set `fetch-depth: 0` on `actions/checkout`, or tags are missing.

A Docker build usually has no `.git`, so pass the version in:

```dockerfile
ARG VERSION
ENV UV_BUILD_VCS_VERSION_FOR_MYPKG=$VERSION
RUN uv sync --locked
```

```console
$ docker build --build-arg VERSION=1.4.0 .
```

To install only the dependencies in an earlier layer, `uv sync --locked --no-install-project` does not build your project.

## Limits

- Slower than plain `uv_build`, which uv runs inside itself. This one needs an isolated environment, like hatchling does.
- `.git`, `node_modules`, virtual environments and tool caches never go into a source archive, even if `source-include` matches them.
- git only, and Python code only, as with `uv_build`.

## Tests

`pytest` runs real `uv build`, `uv sync`, pip and `build` runs. `TEST_UV_BUILD="uv_build==0.8.0"` picks another release.
