"""Writing the version into pyproject.toml must change nothing else."""

import sys

import pytest
import tomlkit

from uv_build_vcs._config import read_project, with_static_version

CASES = {
    "split by other tables": '[project]\nname="x"\ndynamic=["version"]\n[tool.a]\nb=1\n[project.urls]\nA="b"\n[tool.c]\nd=1\n',
    "subtable first": '[project.urls]\nA="b"\n[project]\nname="x"\ndynamic=["version"]\n',
    "dotted keys": 'project.name="x"\nproject.dynamic=["version"]\n[tool.q]\na=1\n',
    "inline": 'project={name="x",dynamic=["version"],urls={a="b"}}\n',
    "comments": '[project]\nname="x"\ndynamic=[ # c\n  "version", # v\n  "readme",\n]\n[[project.authors]]\nname="q"\n',
    "windows line ends": '[project]\r\nname="x"\r\ndynamic=["version"]\r\n[project.urls]\r\na="b"\r\n',
    "no final newline": '[project]\nname="x"\ndynamic=["version"]',
    "byte order mark": '\ufeff[project]\nname="x"\ndynamic=["version"]\n',
}


@pytest.mark.parametrize("text", CASES.values(), ids=CASES)
def test_only_the_version_changes(tmp_path, text):
    (tmp_path / "pyproject.toml").write_bytes(text.encode("utf-8"))
    expected = tomlkit.parse(text.lstrip("\ufeff")).unwrap()
    expected["project"]["dynamic"].remove("version")
    if not expected["project"]["dynamic"]:
        del expected["project"]["dynamic"]
    expected["project"]["version"] = "1.0"
    result = with_static_version(read_project(tmp_path), "1.0")
    if sys.version_info >= (3, 11):
        import tomllib

        assert tomllib.loads(result) == expected
    assert tomlkit.parse(result).unwrap() == expected


@pytest.mark.parametrize(
    "text, message",
    [("[project", "not valid TOML"), ("[tool]", "no [project] table"), ('[project]\ndynamic = "version"', "must be a list")],
)
def test_broken_files_give_a_sentence(tmp_path, capsys, text, message):
    (tmp_path / "pyproject.toml").write_text(text)
    with pytest.raises(SystemExit):
        read_project(tmp_path)
    assert message in capsys.readouterr().err
