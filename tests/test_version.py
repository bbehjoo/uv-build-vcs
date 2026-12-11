import pytest
from packaging.version import Version

from uv_build_vcs._config import Config
from uv_build_vcs._version import next_development_version, resolve_version


def version(project, **settings):
    return resolve_version(project.root, project.name, Config(**settings))


@pytest.mark.parametrize(
    "last, following, expected",
    [
        ("1.4.0", "1.4.1", "1.4.1.dev3"),
        ("1.4", "1.5", "1.5.dev3"),
        ("2.0.0rc1", "2.0.0rc2", "2.0.0rc2.dev3"),
        ("1.0.post1", "1.0.post2", "1.0.post2.dev3"),
        ("1.0.dev4", "1.0", "1.0.dev7"),
        ("1!1.0", "1!1.1", "1!1.1.dev3"),
        ("1.0rc1.post1.dev2", "1.0rc2", "1.0rc1.post1.dev5"),
    ],
)
def test_next_development_version_sorts_between(last, following, expected):
    result = next_development_version(Version(last), 3)
    assert Version(result) == Version(expected)
    assert Version(last) < Version(result) < Version(following)


@pytest.mark.parametrize("tag, expected", [("v1.4.0", "1.4.0"), ("1.4.0", "1.4.0"), ("v2.0.0-rc.1", "2.0.0rc1")])
def test_on_a_tag(project, tag, expected):
    project.tag(tag)
    assert version(project) == expected


def test_after_a_tag(project):
    project.tag("v1.4.0")
    project.commit()
    project.commit()
    short = project.git("rev-parse", "--short", "HEAD")
    assert version(project) == f"1.4.1.dev2+g{short}"
    assert version(project, local=False) == "1.4.1.dev2"


def test_highest_of_two_tags_on_one_commit_wins(project):
    project.tag("v1.0.0rc1", "v1.0.0", "nightly", "v1.0.0-final-build")
    assert version(project) == "1.0.0"


def test_merged_hotfix_does_not_lower_the_version(project):
    project.tag("v1.1.0")
    project.git("checkout", "-q", "-b", "hotfix")
    project.git("checkout", "-q", "main")
    project.commit("feature")
    project.tag("v1.2.0")
    project.git("checkout", "-q", "hotfix")
    project.commit("fix")
    project.tag("v1.1.1")
    project.git("checkout", "-q", "main")
    project.git("merge", "-q", "--no-ff", "-m", "m", "hotfix")
    assert version(project, local=False).startswith("1.2.1.dev")


def test_uncommitted_change_on_a_tag_is_not_the_release(project, capsys):
    project.tag("v1.4.0")
    (project.root / "README.md").write_text("changed")
    assert version(project).startswith("1.4.1.dev0+g")
    assert version(project).endswith(".dirty")
    assert "these files differ from it: README.md." in capsys.readouterr().err
    assert version(project, ignore_dirty=True) == "1.4.0"


def test_untracked_files_do_not_matter(project):
    project.tag("v1.4.0")
    (project.root / "new.txt").write_text("x")
    assert version(project) == "1.4.0"


def test_tag_prefix_and_pattern(project):
    project.tag("api-v3.0.0", "web-9.0.0", "v7.0.0")
    assert version(project, tag_prefix="api-") == "3.0.0"
    assert version(project, tag_pattern=r"web-(?P<version>.+)") == "9.0.0"
    assert version(project) == "7.0.0"


@pytest.mark.parametrize("pattern", ["(", "web-(.+)"])
def test_bad_tag_pattern(project, pattern):
    with pytest.raises(SystemExit):
        version(project, tag_pattern=pattern)


def test_environment_wins(project, monkeypatch):
    project.tag("v1.4.0")
    monkeypatch.setenv("UV_BUILD_VCS_VERSION", "9.0")
    assert version(project) == "9.0"
    monkeypatch.setenv("UV_BUILD_VCS_VERSION_FOR_MYPKG", "8.0")
    assert version(project) == "8.0"
    monkeypatch.setenv("UV_BUILD_VCS_VERSION_FOR_MYPKG", "nope")
    with pytest.raises(SystemExit):
        version(project)


def test_no_tag_is_an_error_not_zero(project, capsys):
    with pytest.raises(SystemExit):
        version(project)
    assert "no version tag found" in capsys.readouterr().err
    assert version(project, fallback_version="0.0.0") == "0.0.0"


def test_shallow_clone(project, tmp_path, capsys):
    from conftest import Project, run

    project.tag("v1.4.0")
    project.commit()
    run("git", "clone", "-q", "--depth", "1", project.root.as_uri(), tmp_path / "shallow", cwd=tmp_path)
    clone = Project.__new__(Project)
    clone.root, clone.name = tmp_path / "shallow", "mypkg"
    with pytest.raises(SystemExit):
        version(clone)
    assert "fetch-depth: 0" in capsys.readouterr().err
    run("git", "clone", "-q", "--depth", "1", "-b", "v1.4.0", project.root.as_uri(), tmp_path / "at-tag", cwd=tmp_path)
    clone.root = tmp_path / "at-tag"
    assert version(clone) == "1.4.0"


def test_not_a_repository_and_no_commits(make, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = make(git=False)
    with pytest.raises(SystemExit):
        version(plain)
    assert "not a git repository" in capsys.readouterr().err
    plain.git("init", "-q")
    with pytest.raises(SystemExit):
        version(plain)
    assert "no commits" in capsys.readouterr().err


def test_ignored_copy_does_not_take_the_outer_version(project, make, capsys):
    (project.root / ".gitignore").write_text("vendor/\n")
    project.commit()
    project.tag("v1.4.0")
    inner = make("proj/vendor/inner", name="inner", git=False)
    with pytest.raises(SystemExit):
        version(inner)
    assert "is not tracked" in capsys.readouterr().err


def test_git_display_settings_do_not_matter(project):
    for number in range(30):
        project.tag(f"v1.{number}.0")
    for name, value in (("column.ui", "always"), ("color.ui", "always"), ("status.branch", "true"), ("core.abbrev", "12")):
        project.git("config", name, value)
    assert version(project) == "1.29.0"
    project.commit()
    assert version(project, local=False) == "1.29.1.dev1"


def test_inside_a_git_hook_of_another_repository(project, make, monkeypatch):
    other = make("other")
    other.tag("v9.9.9")
    project.tag("v1.4.0")
    monkeypatch.setenv("GIT_DIR", str(other.root / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other.root / ".git/index"))
    assert version(project) == "1.4.0"


def test_worktree_submodule_and_subfolder(project, tmp_path):
    from conftest import Project, run

    (project.root / "deep/er").mkdir(parents=True)
    (project.root / "deep/er/pyproject.toml").write_text("")
    project.commit()
    project.tag("v1.4.0")
    project.git("worktree", "add", "-q", str(tmp_path / "tree"))
    outer = tmp_path / "outer"
    outer.mkdir()
    run("git", "init", "-q", cwd=outer)
    run("git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", project.root.as_uri(), "sub", cwd=outer)
    for place in (tmp_path / "tree", outer / "sub", project.root / "deep/er"):
        one = Project.__new__(Project)
        one.root, one.name = place, "mypkg"
        assert version(one) == "1.4.0", place


@pytest.mark.parametrize(
    "tags, here, later",
    [
        (["v2", "v2.0.0"], "2.0.0", "2.0.1.dev1"),
        (["v2.0.0", "v2"], "2.0.0", "2.0.1.dev1"),
        (["v1.2.0", "v1.2"], "1.2.0", "1.2.1.dev1"),
        (["v2"], "2", "3.dev1"),
        (["v1.4.0", "20240115"], "1.4.0", "1.4.1.dev1"),
    ],
)
def test_floating_and_date_tags(project, tags, here, later):
    project.tag(*tags)
    assert version(project) == here
    project.commit()
    assert version(project, local=False) == later


def test_unusable_tag_on_this_commit_is_mentioned(project, capsys):
    project.tag("v1.3.0")
    project.commit()
    project.tag("v1.4.0-final")
    assert version(project, local=False) == "1.3.1.dev1"
    assert "v1.4.0-final is checked out, but it is not a valid" in capsys.readouterr().err


def test_untracked_copy_in_another_repository(project, make, capsys):
    project.tag("v8.8")
    inner = make("proj/inner", name="inner", git=False)
    with pytest.raises(SystemExit):
        version(inner)
    assert "is not tracked" in capsys.readouterr().err


def test_missing_prefix_is_suggested(project, capsys):
    project.tag("api-v1.0.0")
    with pytest.raises(SystemExit):
        version(project)
    assert "set tag-prefix = 'api-'" in capsys.readouterr().err
