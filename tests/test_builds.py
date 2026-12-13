"""Real builds through uv, pip and build. Nothing here is mocked."""

import email
import os
import re
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from conftest import UV_BUILD, run
from packaging.requirements import Requirement

# Python 3.9 before 3.9.17, such as the one macOS ships, has no extraction filters.
DATA_ONLY = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


def snapshot(root: Path):
    return {
        p.relative_to(root): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and not {".git", ".venv", "dist"} & set(p.relative_to(root).parts) and p.name != "uv.lock"
    }


def wheel_metadata(path):
    with zipfile.ZipFile(path) as wheel:
        name = next(n for n in wheel.namelist() if n.endswith(".dist-info/METADATA"))
        return email.message_from_bytes(wheel.read(name))


def installed(python, name="mypkg"):
    code = f"import importlib.metadata as m, {name} as p; print(m.version('{name}')); print(p.__file__)"
    return run(python, "-c", code, cwd=Path(python).parent).stdout.split("\n")[:2]


def test_uv_build_makes_both_and_changes_nothing(project):
    project.tag("v1.4.0")
    before = snapshot(project.root)
    assert "warning" not in project.build().stderr
    assert project.built() == ["mypkg-1.4.0-py3-none-any.whl", "mypkg-1.4.0.tar.gz"]
    assert snapshot(project.root) == before
    assert project.git("status", "--porcelain", "--untracked-files=no") == ""
    assert wheel_metadata(project.root / "dist/mypkg-1.4.0-py3-none-any.whl")["Version"] == "1.4.0"


def test_a_build_leaves_the_change_time_of_every_file_alone(project):
    def change_times():
        files = (p for p in project.root.rglob("*") if p.is_file() and ".git" not in p.parts)
        return {path: path.stat().st_ctime_ns for path in files}

    project.tag("v1.4.0")
    before = change_times()
    project.build()
    after = change_times()
    assert {path: after[path] for path in before} == before


README_KEYS = """
[tool.uv]
cache-keys = [
    { file = "pyproject.toml" },
    { git = { commit = true, tags = true } },
    { env = "UV_BUILD_VCS_VERSION_FOR_MYPKG" },
]
"""


@pytest.mark.parametrize("keys", ["", README_KEYS, '[tool.uv]\ncache-keys = [{ file = "src/**/*.py" }]\n'])
def test_a_second_sync_builds_nothing(make, keys):
    project = make(extra=keys)
    project.tag("v1.4.0")
    assert "Built mypkg" in run("uv", "sync", "-p", sys.executable, cwd=project.root).stderr
    for _ in range(2):
        assert "Built" not in run("uv", "sync", "-p", sys.executable, cwd=project.root).stderr


def test_the_chosen_uv_build_is_the_one_used(project):
    project.tag("v1.0")
    project.build("--wheel")
    with zipfile.ZipFile(project.root / "dist/mypkg-1.0-py3-none-any.whl") as wheel:
        generator = re.search(r"Generator: uv (.+)", wheel.read("mypkg-1.0.dist-info/WHEEL").decode())[1].strip()
    assert Requirement(UV_BUILD).specifier.contains(generator), generator


def test_source_archive_has_a_fixed_version_and_builds_without_git(project, tmp_path):
    project.tag("v1.4.0")
    project.build("--sdist")
    with tarfile.open(project.root / "dist/mypkg-1.4.0.tar.gz") as archive:
        archive.extractall(tmp_path / "x", **DATA_ONLY)
    unpacked = tmp_path / "x/mypkg-1.4.0"
    text = (unpacked / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "1.4.0"' in text and "dynamic" not in text
    assert "uv-build-vcs" not in text and "uv_build_vcs" not in text
    run("uv", "build", "--wheel", "-o", tmp_path / "w", cwd=unpacked)
    assert [p.name for p in (tmp_path / "w").glob("*.whl")] == ["mypkg-1.4.0-py3-none-any.whl"]


def test_same_files_as_plain_uv_build(project, make):
    extra = """
    [tool.uv.build-backend]
    source-include = ["docs/**"]
    data = { data = "assets" }
    """
    pair = make("a", extra=extra), make("b", extra=extra)
    for one in pair:
        for name in ("docs/deep/a.md", "assets/share/x.txt", "src/mypkg/sub/mod.py", "src/mypkg/py.typed", "secret.txt"):
            (one.root / name).parent.mkdir(parents=True, exist_ok=True)
            (one.root / name).write_text(name)
        one.commit()
        one.tag("v2.0")
    plain = pair[1].root / "pyproject.toml"
    text = plain.read_text(encoding="utf-8").replace('dynamic = ["version"]', 'version = "2.0"')
    text = text.replace('"uv-build-vcs", ', "").replace('"uv_build_vcs"', '"uv_build"')
    plain.write_text(text, encoding="utf-8")
    contents = []
    for one in pair:
        one.build()
        with zipfile.ZipFile(one.root / "dist/mypkg-2.0-py3-none-any.whl") as wheel:
            files = {n: wheel.read(n) for n in wheel.namelist()}
        with tarfile.open(one.root / "dist/mypkg-2.0.tar.gz") as archive:
            names = sorted(archive.getnames())
        contents.append((files, names))
    assert contents[0][1] == contents[1][1]
    assert sorted(contents[0][0]) == sorted(contents[1][0])
    for name, data in contents[0][0].items():
        # Plain uv_build runs inside uv itself, so the generator line can name another patch release.
        if not name.endswith((".dist-info/WHEEL", ".dist-info/RECORD")):
            assert data == contents[1][0][name], name
    assert "mypkg-2.0/docs/deep/a.md" in contents[0][1] and "mypkg-2.0/secret.txt" not in contents[0][1]


def test_sync_is_editable_and_follows_tags(make):
    project = make(extra="""
    [tool.uv]
    cache-keys = [{ file = "pyproject.toml" }, { git = { commit = true, tags = true } }]
    """)
    project.tag("v1.4.0")
    run("uv", "sync", "-p", sys.executable, cwd=project.root)
    python = project.root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    version, file = installed(python)
    assert version == "1.4.0"
    assert Path(file).resolve() == (project.root / "src/mypkg/__init__.py").resolve()
    (project.root / "src/mypkg/__init__.py").write_text("VALUE = 22\n")
    assert run(python, "-c", "import mypkg; print(mypkg.VALUE)", cwd=project.root.parent).stdout.strip() == "22"
    project.commit()
    run("uv", "sync", "-p", sys.executable, cwd=project.root)
    assert re.match(r"1\.4\.1\.dev1\+g", installed(python)[0])
    project.tag("v1.5.0")
    run("uv", "sync", "-p", sys.executable, cwd=project.root)
    assert installed(python)[0] == "1.5.0"
    run("uv", "lock", "--check", cwd=project.root)
    assert run("uv", "run", "python", "-c", "import mypkg; print(1)", cwd=project.root).stdout.strip() == "1"


def test_lock_file_does_not_change_with_each_commit(project):
    project.tag("v1.4.0")
    run("uv", "lock", cwd=project.root)
    before = (project.root / "uv.lock").read_text()
    project.commit()
    run("uv", "lock", cwd=project.root)
    assert (project.root / "uv.lock").read_text() == before


def test_pip_and_build(project, venv, tmp_path):
    project.tag("v1.4.0")
    run(sys.executable, "-m", "build", "--installer", "uv", "-o", tmp_path / "o", cwd=project.root)
    assert len(list((tmp_path / "o").glob("mypkg-1.4.0*"))) == 2
    run("uv", "pip", "install", "-q", "-p", venv, "pip", cwd=tmp_path)
    run(venv, "-m", "pip", "install", "-q", "-e", project.root, cwd=tmp_path)
    version, file = installed(venv)
    assert version == "1.4.0"
    assert Path(file).resolve() == (project.root / "src/mypkg/__init__.py").resolve()
    run(venv, "-m", "pip", "install", "-q", "--force-reinstall", project.root, cwd=tmp_path)
    assert "site-packages" in installed(venv)[1]


def test_install_from_a_git_url(project, venv, tmp_path):
    project.tag("v1.4.0")
    project.commit()
    url = "mypkg @ git+" + project.root.as_uri()
    run("uv", "pip", "install", "-q", "-p", venv, url + "@v1.4.0", cwd=tmp_path)
    assert installed(venv)[0] == "1.4.0"
    run("uv", "pip", "install", "-q", "-p", venv, url + "@main", cwd=tmp_path)
    assert installed(venv)[0].startswith("1.4.1.dev1+g")


def test_workspace_with_a_tag_prefix_per_package(make, tmp_path):
    root = make("ws", name="root-pkg", settings='tag-prefix = "root-"\n', extra="""
    [tool.uv.workspace]
    members = ["packages/*"]
    """)
    make("ws/packages/api", name="api", settings='tag-prefix = "api-"\n', git=False)
    make("ws/packages/web", name="web", settings='tag-prefix = "web-"\n', git=False)
    root.commit()
    root.tag("root-v1.0", "api-v2.0", "web-3.0")
    root.build("--all-packages", "--wheel")
    assert root.built() == ["api-2.0-py3-none-any.whl", "root_pkg-1.0-py3-none-any.whl", "web-3.0-py3-none-any.whl"]
    run("uv", "sync", "--all-packages", "-p", sys.executable, cwd=root.root)


def test_errors_are_readable(project, make):
    result = project.build(ok=False)
    assert result.returncode != 0
    assert "no version tag found" in result.stderr and "Traceback" not in result.stderr
    wrong = make("w", settings='tag_prefix = "x"\n')
    assert "unknown setting 'tag_prefix'" in wrong.build(ok=False).stderr
    both = make("v")
    path = both.root / "pyproject.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("dynamic", 'version = "1"\ndynamic'), encoding="utf-8")
    both.commit()
    both.tag("v1.0")
    assert both.build(ok=False).returncode != 0


def test_big_ignored_folders_are_not_copied(project):
    from uv_build_vcs._shadow import shadow_project

    for folder, marker in (("node_modules/x", "a.js"), ("myenv", "pyvenv.cfg"), (".git/zz", "b")):
        (project.root / folder).mkdir(parents=True)
        (project.root / folder / marker).write_text("x")
    with shadow_project(project.root, "new", str(project.root / "dist")) as shadow:
        names = {p.name for p in shadow.iterdir()}
        assert names == {"src", "README.md", "pyproject.toml"}
        assert (shadow / "pyproject.toml").read_text() == "new"
    assert not shadow.exists()
    assert "comment that must survive" in (project.root / "pyproject.toml").read_text(encoding="utf-8")


def test_read_only_files_survive(project):
    target = project.root / "src/mypkg/__init__.py"
    target.chmod(0o444)
    project.tag("v1.0")
    project.build("--wheel")
    assert not os.access(target, os.W_OK)
    target.chmod(0o644)


def test_version_file(make, venv, tmp_path):
    project = make(settings='version-file = "src/mypkg/_version.py"\n')
    (project.root / ".gitignore").write_text("_version.py\n")
    project.commit()
    project.tag("v1.4.0")
    real = project.root / "src/mypkg/_version.py"
    real.write_text("stale = True\n")
    project.build()
    assert real.read_text() == "stale = True\n"
    with zipfile.ZipFile(project.root / "dist/mypkg-1.4.0-py3-none-any.whl") as wheel:
        scope = {}
        exec(wheel.read("mypkg/_version.py"), scope)
    assert scope["__version__"] == "1.4.0" and scope["version_tuple"] == (1, 4, 0)
    run("uv", "pip", "install", "-q", "-p", venv, "-e", project.root, cwd=tmp_path)
    code = "from mypkg._version import version; print(version)"
    assert run(venv, "-c", code, cwd=tmp_path).stdout.strip() == "1.4.0"
    project.git("add", "-f", "src/mypkg/_version.py")
    refused = run("uv", "pip", "install", "-p", venv, "--reinstall", "-e", project.root, cwd=tmp_path, ok=False)
    assert "is tracked by git" in refused.stderr
    for bad in ("../x.py", "src/mypkg/v.txt", "src/none/v.py"):
        path = project.root / "pyproject.toml"
        path.write_text(re.sub('version-file = .*', f'version-file = "{bad}"', path.read_text(encoding="utf-8")), encoding="utf-8")
        result = project.build("--wheel", ok=False)
        assert result.returncode and "version-file" in result.stderr


@pytest.mark.parametrize(
    "settings",
    [
        "",
        'module-root = ""\nmodule-name = "other.deep"\nnamespace = true\n',
        'module-root = "lib/python"\n',
        'source-include = ["docs/**", "/extra/*.txt"]\n',
        'source-include = ["**/*.txt"]\n',
        'source-include = ["*.txt"]\n',
        'data = { scripts = "bin", data = "share/x" }\n',
    ],
)
def test_every_layout_packs_the_same_files(make, settings):
    """The copy leaves folders out to stay fast. It must never leave out one that uv_build would have packed."""
    found = []
    for folder in ("a", "b"):
        one = make(folder, extra='[tool.uv.build-backend]\n' + settings)
        text = (one.root / "pyproject.toml").read_text(encoding="utf-8")
        text = text.replace("requires-python", 'license = "MIT"\nlicense-files = ["legal/*.txt", "LICEN[CS]E*"]\nrequires-python')
        for name in (
            "other/deep/__init__.py", "lib/python/mypkg/__init__.py", "docs/a/b.md", "extra/x.txt", "extra/y/z.txt",
            "top.txt", "bin/run.sh", "share/x/y.dat", "share/no.dat", "legal/one.txt", "LICENSE", "unused/q.txt",
        ):
            (one.root / name).parent.mkdir(parents=True, exist_ok=True)
            (one.root / name).write_text(name)
        if folder == "b":
            text = text.replace('dynamic = ["version"]', 'version = "2.0"')
            text = text.replace('"uv-build-vcs", ', "").replace('"uv_build_vcs"', '"uv_build"')
        (one.root / "pyproject.toml").write_text(text, encoding="utf-8")
        one.commit()
        one.tag("v2.0")
        one.build()
        with zipfile.ZipFile(one.root / "dist/mypkg-2.0-py3-none-any.whl") as wheel:
            names = sorted(wheel.namelist())
        with tarfile.open(one.root / "dist/mypkg-2.0.tar.gz") as archive:
            # Up to 0.12, uv_build itself packs .git and dist when source-include starts with **.
            packed = [n for n in archive.getnames() if not re.match(r"mypkg-2\.0/(\.git|dist)(/|$)", n)]
            found.append((names, sorted(packed)))
    assert found[0] == found[1]


def test_unrelated_folders_are_left_out(project):
    from uv_build_vcs._config import folders_used, read_config, read_project

    document = read_project(project.root)
    assert folders_used(project.root, document, read_config(document)) - {""} == {"src", "README.md"}


def compare_with_plain(make, settings="", name="mypkg", readme="README.md", prepare=lambda root: None):
    """Build the same project with this backend and with uv_build, and require the same files in both archives."""
    found = []
    for folder in ("a/x", "b/x"):
        one = make(folder, name=name, extra="[tool.uv.build-backend]\n" + settings)
        prepare(one.root)
        path = one.root / "pyproject.toml"
        text = path.read_text(encoding="utf-8").replace('"README.md"', f'"{readme}"')
        if folder == "b/x":
            text = text.replace('dynamic = ["version"]', 'version = "2.0"')
            text = text.replace('"uv-build-vcs", ', "").replace('"uv_build_vcs"', '"uv_build"')
        path.write_text(text, encoding="utf-8")
        one.commit()
        one.tag("v2.0")
        one.build("--sdist", "--wheel")
        archives = sorted(one.built())
        with zipfile.ZipFile(one.root / "dist" / archives[0]) as wheel:
            names = {n: wheel.read(n) for n in wheel.namelist() if not n.endswith(("/WHEEL", "/RECORD"))}
        with tarfile.open(one.root / "dist" / archives[1]) as archive:
            found.append((archives, names, sorted(archive.getnames())))
    assert found[0] == found[1]
    return found[0]


def write(root, *names):
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)


def test_nothing_inside_the_package_is_left_out(make):
    inside = ["static/node_modules/a.js", "env/pyvenv.cfg", "env/x.txt", "cache/CACHEDIR.TAG", ".tox/a", ".hg/a", "dist/a"]
    _, wheel, _ = compare_with_plain(make, prepare=lambda root: write(root, *(f"src/mypkg/{name}" for name in inside)))
    assert {f"mypkg/{name}" for name in inside} <= set(wheel)


def test_default_excludes_off(make):
    settings = "default-excludes = false\n"
    compare_with_plain(make, settings, prepare=lambda root: write(root, "src/mypkg/__pycache__/a.pyc"))


@pytest.mark.parametrize("module_root", ["", ".", "./"])
@pytest.mark.parametrize("name", ["mypkg", "My-Pkg", "Foo.Bar"])
def test_flat_layouts(make, module_root, name):
    module = re.sub(r"[-.]", "_", name).lower()
    compare_with_plain(
        make, f'module-root = "{module_root}"\n', name, prepare=lambda root: write(root, f"{module}/__init__.py", "big/data.bin")
    )


def test_stubs(make):
    settings = 'module-root = ""\n'
    compare_with_plain(make, settings, "Foo-Stubs", prepare=lambda root: write(root, "foo-stubs/__init__.pyi"))


def test_readme_above_the_project(make):
    _, wheel, _ = compare_with_plain(make, readme="../R.md", prepare=lambda root: write(root.parent, "R.md"))
    assert b"R.md" in wheel["mypkg-2.0.dist-info/METADATA"]


LINKS = {
    "src": ("real", "real/mypkg/__init__.py"),
    "src/mypkg": ("../real", "real/__init__.py"),
    "assets": ("real", "real/share/a.txt"),
    "src/mypkg/folder": ("../../real", "real/b.txt"),
    "src/mypkg/file.txt": ("../../real/b.txt", "real/b.txt"),
    "src/mypkg/gone": ("nowhere", "real/b.txt"),
    "src/mypkg/loop": ("..", "real/b.txt"),
}


@pytest.mark.skipif(os.name == "nt", reason="needs the right to make symbolic links")
@pytest.mark.parametrize("kind", ["--wheel", "--sdist"])
@pytest.mark.parametrize("link", LINKS)
def test_links_do_what_they_do_in_plain_uv_build(make, link, kind):
    """uv_build accepts some links and refuses others. Either way the answer must be the same."""
    goal, real = LINKS[link]
    results = []
    for folder in ("a/x", "b/x"):
        extra = '[tool.uv.build-backend]\ndata = { data = "assets" }\n' if link == "assets" else ""
        one = make(folder, extra=extra)
        write(one.root, real)
        if (one.root / link).is_dir():
            shutil.rmtree(one.root / link)
        (one.root / link).symlink_to(goal)
        if folder == "b/x":
            path = one.root / "pyproject.toml"
            text = path.read_text(encoding="utf-8").replace('dynamic = ["version"]', 'version = "2.0"')
            path.write_text(text.replace('"uv-build-vcs", ', "").replace('"uv_build_vcs"', '"uv_build"'), encoding="utf-8")
        one.commit()
        one.tag("v2.0")
        if one.build(kind, ok=False).returncode:
            results.append("refused")
        elif kind == "--wheel":
            with zipfile.ZipFile(one.root / "dist/mypkg-2.0-py3-none-any.whl") as archive:
                results.append(archive.namelist())
        else:
            with tarfile.open(one.root / "dist/mypkg-2.0.tar.gz") as archive:
                results.append(sorted(archive.getnames()))
        assert one.git("status", "--porcelain", "--untracked-files=no") == ""
    assert results[0] == results[1]


@pytest.mark.skipif(os.name == "nt", reason="needs the right to make symbolic links")
def test_version_file_through_a_link_leaves_the_real_file(make):
    project = make(settings='version-file = "src/mypkg/_version.py"\n')
    (project.root / "src/mypkg/_version.py").write_text("mine")
    (project.root / ".gitignore").write_text("_version.py\n")
    (project.root / "src").rename(project.root / "real")
    (project.root / "src").symlink_to("real")
    project.commit()
    project.tag("v1.0")
    project.build("--wheel")
    assert (project.root / "real/mypkg/_version.py").read_text() == "mine"
    assert project.git("status", "--porcelain", "--untracked-files=no") == ""


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows thing")
def test_junctions(project):
    import _winapi

    (project.root / "src").rename(project.root / "real")
    _winapi.CreateJunction(str(project.root / "real"), str(project.root / "src"))
    write(project.root, "other/b.txt")
    project.git("add", "-A")
    project.tag("v1.0")
    run("git", "config", "core.fsmonitor", "false", cwd=project.root)
    before = snapshot(project.root)
    project.build("--wheel", env={"UV_BUILD_VCS_VERSION": "1.0"})
    assert snapshot(project.root) == before
    # One leading back to its own parent: uv_build refuses it, and the copy must not recurse for ever.
    _winapi.CreateJunction(str(project.root), str(project.root / "real/mypkg/loop"))
    refused = project.build("--wheel", ok=False, env={"UV_BUILD_VCS_VERSION": "1.0"})
    assert refused.returncode and "Traceback" not in refused.stderr
    (project.root / "real/mypkg/loop").rmdir()
    assert snapshot(project.root) == before


def test_files_next_to_the_version_file_are_safe(make):
    project = make(settings='version-file = "src/mypkg/_version.py"\n')
    write(project.root, "src/mypkg/_version.py.tmp", "src/mypkg/_version.py")
    (project.root / ".gitignore").write_text("_version.py\n")
    project.commit()
    project.tag("v1.0")
    project.build("--wheel")
    assert (project.root / "src/mypkg/_version.py.tmp").read_text() == "src/mypkg/_version.py.tmp"
    assert (project.root / "src/mypkg/_version.py").read_text() == "src/mypkg/_version.py"


def test_a_changed_version_variable_rebuilds_with_the_readme_settings(make, monkeypatch):
    project = make(extra=README_KEYS)
    run("uv", "lock", cwd=project.root, env={"UV_BUILD_VCS_VERSION_FOR_MYPKG": "1.0"})
    (project.root / ".git").rename(project.root.parent / "gone")
    python = project.root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    for wanted in ("1.4.0", "1.5.0"):
        monkeypatch.setenv("UV_BUILD_VCS_VERSION_FOR_MYPKG", wanted)
        run("uv", "sync", "--locked", "-p", sys.executable, cwd=project.root)
        assert installed(python)[0] == wanted


@pytest.mark.skipif(os.name == "nt", reason="needs symbolic links and Unix permissions")
@pytest.mark.parametrize("include", ["", 'source-include = ["*.txt"]\n'])
def test_unreachable_things_next_to_the_package_do_not_matter(make, include):
    project = make(extra="[tool.uv.build-backend]\n" + include if include else "")
    write(project.root, "data/ok.log", "data/locked/x", "notes.txt")
    (project.root / "loop").symlink_to("loop")
    (project.root / "latest.log").symlink_to("data/ok.log")
    (project.root / "hidden").symlink_to("data/locked/x")
    project.commit()
    project.tag("v1.0")
    (project.root / "data/locked").chmod(0)
    try:
        project.build("--sdist", "--wheel")
    finally:
        (project.root / "data/locked").chmod(0o755)
    with tarfile.open(project.root / "dist/mypkg-1.0.tar.gz") as archive:
        assert ("mypkg-1.0/notes.txt" in archive.getnames()) == bool(include)


def test_vendored_backend_keeps_its_name():
    import tomlkit

    from uv_build_vcs._config import with_static_version

    text = '[project]\nname="x"\ndynamic=["version"]\n[build-system]\nrequires=["uv_build"]\nbuild-backend="uv_build_vcs"\n'
    assert 'build-backend="uv_build"' in with_static_version(tomlkit.parse(text), "1.0")
    assert 'uv_build_vcs' in with_static_version(tomlkit.parse(text + 'backend-path=["_vendor"]\n'), "1.0")
