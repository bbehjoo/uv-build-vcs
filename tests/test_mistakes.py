"""Settings of the wrong kind and files in odd places: a sentence, or the same result as plain uv_build. Never a traceback."""

import errno
import zipfile

import pytest
from conftest import run
from packaging.version import Version

from uv_build_vcs import _hooks
from uv_build_vcs._config import Config, read_project, with_static_version
from uv_build_vcs._version import resolve_version
from uv_build_vcs._version_file import write_version_file


def rewrite(project, old, new):
    path = project.root / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


WRONG = {
    "our settings as a string": ("[project]", 'tool.uv-build-vcs = "x"\n[project]', "must be a table"),
    "data as a string": ("[build-system]", "[tool.uv.build-backend]\ndata = 'x'\n[build-system]", "data"),
    "module-name as a number": ("[build-system]", "[tool.uv.build-backend]\nmodule-name = 5\n[build-system]", "module-name"),
    "source-include of numbers": ("[build-system]", "[tool.uv.build-backend]\nsource-include = [1]\n[build-system]", "source-include"),
    "readme as a number": ('readme = "README.md"', "readme = 5", "readme"),
    "license as a number": ('readme = "README.md"', "license = 5", "license"),
    "version-file is a folder": ("[build-system]", '[tool.uv-build-vcs]\nversion-file = "src/mypkg/sub.py"\n[build-system]', "is a folder"),
}


@pytest.mark.parametrize("old, new, message", WRONG.values(), ids=WRONG)
def test_a_wrong_setting_gives_a_sentence(project, old, new, message):
    (project.root / "src/mypkg/sub.py").mkdir()
    rewrite(project, old, new)
    project.commit()
    project.tag("v1.0")
    result = project.build("--wheel", ok=False)
    assert result.returncode != 0
    assert message in result.stderr and "Traceback" not in result.stderr, result.stderr


def test_a_file_that_is_not_utf8(tmp_path, capsys):
    # uv refuses such a file itself. pip and build hand it to the backend.
    (tmp_path / "pyproject.toml").write_bytes(b'# caf\xe9\n[project]\nname = "x"\n')
    with pytest.raises(SystemExit):
        read_project(tmp_path)
    assert "is not saved as UTF-8" in capsys.readouterr().err


def test_a_path_too_long_for_the_system_says_what_to_do(monkeypatch, capsys):
    def too_long(*args):
        raise OSError(errno.ENAMETOOLONG, "File name too long", "x" * 300)

    monkeypatch.setattr(_hooks, "_build", too_long)
    with pytest.raises(SystemExit):
        _hooks.build_wheel("dist")
    assert "at a shorter folder" in capsys.readouterr().err

    def full(*args):
        raise OSError(errno.ENOSPC, "No space left on device", "disk.img")

    monkeypatch.setattr(_hooks, "_build", full)
    with pytest.raises(SystemExit):
        _hooks.build_wheel("dist")
    assert "at a folder with more room" in capsys.readouterr().err


def test_version_file_that_names_real_code_is_refused(make):
    project = make(settings='version-file = "src/mypkg/__init__.py"\n')
    project.tag("v1.0")
    result = project.build(ok=False)
    assert result.returncode != 0 and "is tracked by git, and a build writes over it" in result.stderr
    assert (project.root / "src/mypkg/__init__.py").read_text() == "VALUE = 1\n"


def test_a_read_only_version_file_is_replaced_in_an_editable_install(make, venv, tmp_path):
    project = make(settings='version-file = "src/mypkg/_version.py"\n')
    (project.root / ".gitignore").write_text("_version.py\n")
    project.commit()
    project.tag("v1.4.0")
    real = project.root / "src/mypkg/_version.py"
    real.write_text("old = True\n")
    real.chmod(0o444)
    run("uv", "pip", "install", "-q", "-p", venv, "-e", project.root, cwd=tmp_path)
    assert "1.4.0" in real.read_text()


@pytest.mark.parametrize(
    "version, expected",
    [
        ("1.4.0", (1, 4, 0)),
        ("1.4.1.dev3+g1a2b3c4", (1, 4, 1, "dev3", "g1a2b3c4")),
        ("1.0rc1", (1, 0, "rc1")),
        ("1.0.post1", (1, 0, "post1")),
        ("1!2.0", ("1!", 2, 0)),
    ],
)
def test_version_tuple_has_every_part(tmp_path, version, expected):
    write_version_file(tmp_path / "_version.py", version)
    scope = {}
    exec((tmp_path / "_version.py").read_text(), scope)
    assert scope["__version_tuple__"] == expected and Version(scope["__version__"]) == Version(version)


def test_capital_v_and_a_pattern_whose_version_can_be_missing(project, make):
    project.tag("V1.2.3")
    assert resolve_version(project.root, "mypkg", Config()) == "1.2.3"
    other = make("other")
    other.tag("release", "release-2.0")
    assert resolve_version(other.root, "mypkg", Config(tag_pattern=r"release(?:-(?P<version>.+))?")) == "2.0"


def wheel_files(project):
    project.commit()
    project.tag("v2.0")
    project.build("--wheel")
    with zipfile.ZipFile(project.root / "dist/mypkg-2.0-py3-none-any.whl") as wheel:
        return {name: wheel.read(name) for name in wheel.namelist() if not name.endswith(("/WHEEL", "/RECORD"))}


def test_licence_above_the_project_as_in_plain_uv_build(make, tmp_path):
    found = []
    for top in ("a", "b"):
        (tmp_path / top).mkdir()
        (tmp_path / top / "LICENSE").write_text("Licence text\n")
        one = make(f"{top}/pkgs/x")
        rewrite(one, 'readme = "README.md"', 'readme = "README.md"\nlicense = { file = "../../LICENSE" }')
        if top == "b":
            rewrite(one, 'dynamic = ["version"]', 'version = "2.0"')
            rewrite(one, '"uv-build-vcs", ', "")
            rewrite(one, '"uv_build_vcs"', '"uv_build"')
        found.append(wheel_files(one))
    assert found[0] == found[1]
    assert b"Licence text" in found[0]["mypkg-2.0.dist-info/METADATA"]


def test_windows_line_ends_are_kept_on_the_added_lines(tmp_path):
    text = '[project]\r\nname = "x"\r\ndynamic = ["version"]\r\n\r\n[build-system]\r\nrequires = ["uv-build-vcs"]\r\nbuild-backend = "uv_build_vcs"\r\n'
    (tmp_path / "pyproject.toml").write_bytes(text.encode())
    result = with_static_version(read_project(tmp_path), "1.0")
    assert 'version = "1.0"\r\n' in result and "\n" not in result.replace("\r\n", "")
    # One such line end inside a file of the other kind changes nothing.
    (tmp_path / "pyproject.toml").write_bytes(b'[project]\nname = "x"\ndynamic = ["version"]\ndescription = """a\r\nb"""\n')
    assert with_static_version(read_project(tmp_path), "1.0").count("\r\n") == 1


def test_readme_named_through_the_folder_above(make):
    project = make("x")
    rewrite(project, 'readme = "README.md"', 'readme = "../x/README.md"')
    assert b"H\xc3\xa9llo" in wheel_files(project)["mypkg-2.0.dist-info/METADATA"]


def test_version_file_tracked_by_a_submodule_is_refused(make, tmp_path):
    inner = make("inner")
    (inner.root / "_version.py").write_text("real = True\n")
    inner.commit()
    project = make("outer", settings='version-file = "src/mypkg/vendored/_version.py"\n')
    project.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", inner.root.as_uri(), "src/mypkg/vendored")
    project.commit()
    project.tag("v1.0")
    result = project.build("--wheel", ok=False)
    assert result.returncode != 0 and "is tracked by git" in result.stderr
