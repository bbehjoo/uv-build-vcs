import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
# Set to test against another release, for example TEST_UV_BUILD="uv_build==0.8.0".
UV_BUILD = os.environ.get("TEST_UV_BUILD", "uv_build>=0.13,<0.14")


def run(*args, cwd, ok=True, env=None):
    result = subprocess.run(
        [str(a) for a in args], cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
        env={**os.environ, **(env or {})},
    )
    if ok and result.returncode:
        raise AssertionError(f"{args} failed\n{result.stdout}\n{result.stderr}")
    return result


@pytest.fixture(scope="session")
def links(tmp_path_factory):
    """A folder with this package built as a wheel, for isolated builds to find."""
    folder = tmp_path_factory.mktemp("links")
    run("uv", "build", "--wheel", "-o", folder, cwd=REPO)
    return folder


@pytest.fixture(autouse=True)
def isolated(monkeypatch, links, tmp_path):
    monkeypatch.setenv("UV_FIND_LINKS", str(links))
    monkeypatch.setenv("PIP_FIND_LINKS", str(links))
    for name in list(os.environ):
        if name.startswith(("UV_BUILD_VCS_", "VIRTUAL_ENV")):
            monkeypatch.delenv(name)
    # Rebuilt on every test session under the same version, so never take it from uv's cache.
    monkeypatch.setenv("UV_CACHE_DIR", str(links / "cache"))
    monkeypatch.setenv("UV_LINK_MODE", "copy")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "t")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.invalid")


class Project:
    def __init__(self, root: Path, name="mypkg", settings="", extra="", git=True):
        self.root, self.name = root, name
        module = root / "src" / name.replace("-", "_")
        module.mkdir(parents=True)
        (module / "__init__.py").write_text("VALUE = 1\n")
        (root / "README.md").write_text("Héllo\n", encoding="utf-8")
        (root / "pyproject.toml").write_text(
            textwrap.dedent(f"""\
            # a comment that must survive
            [project]
            name = "{name}"
            dynamic = ["version"]
            readme = "README.md"
            requires-python = ">=3.9"

            [build-system]
            requires = ["uv-build-vcs", "{UV_BUILD}"]
            build-backend = "uv_build_vcs"
            """) + textwrap.dedent(extra) + ("[tool.uv-build-vcs]\n" + settings if settings else ""),
            encoding="utf-8",
        )
        if git:
            self.git("init", "-q", "-b", "main")
            self.commit()

    def git(self, *args):
        return run("git", *args, cwd=self.root).stdout.strip()

    def commit(self, message="c"):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def tag(self, *names):
        for name in names:
            self.git("tag", name)

    def build(self, *args, ok=True, env=None):
        return run("uv", "build", *args, cwd=self.root, ok=ok, env=env)

    def built(self):
        return sorted(p.name for p in (self.root / "dist").iterdir() if p.name != ".gitignore")


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path / "proj")


@pytest.fixture
def make(tmp_path):
    def make(folder="proj", **kwargs):
        return Project(tmp_path / folder, **kwargs)

    return make


@pytest.fixture
def venv(tmp_path):
    path = tmp_path / "env"
    run("uv", "venv", "-q", "-p", sys.executable, path, cwd=tmp_path)
    return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
