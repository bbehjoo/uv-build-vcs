"""Source archives from git, shallow CI clones, version schemes, the version file's commit, and leftovers of killed builds."""

import os
import tarfile
import time
import zipfile

import pytest
from conftest import run

from uv_build_vcs import _hooks
from uv_build_vcs._config import Config
from uv_build_vcs._shadow import _remove_stale
from uv_build_vcs._version import resolve_version

# Python 3.9 before 3.9.17, such as the one macOS ships, has no extraction filters.
DATA_ONLY = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}

ARCHIVAL = "node: $Format:%H$\nnode-date: $Format:%cI$\ndescribe-name: $Format:%(describe:tags=true,match=*[0-9]*)$\nref-names: $Format:%D$\n"


def version(root, **settings):
    return resolve_version(root, "mypkg", Config(**settings))


def unpack_archive(project, tmp_path, ref, name):
    """What GitHub serves as the tarball of a commit: no .git, and .git_archival.txt filled in."""
    archive = tmp_path / f"{name}.tar"
    project.git("archive", "--format=tar", f"--prefix={name}/", "-o", str(archive), ref)
    with tarfile.open(archive) as tar:
        tar.extractall(tmp_path / "unpacked", **DATA_ONLY)
    return tmp_path / "unpacked" / name


@pytest.fixture
def archived(project):
    (project.root / ".git_archival.txt").write_text(ARCHIVAL)
    (project.root / ".gitattributes").write_text(".git_archival.txt export-subst\n")
    project.commit()
    return project


def test_a_git_archive_of_a_tag_carries_its_version(archived, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    archived.tag("v1.4.0")
    unpacked = unpack_archive(archived, tmp_path, "v1.4.0", "mypkg-1.4.0")
    assert version(unpacked) == "1.4.0"
    # The fallback is for when nothing knows better.
    assert version(unpacked, fallback_version="9999") == "1.4.0"
    run("uv", "build", "--wheel", "-o", tmp_path / "w", cwd=unpacked, env={"GIT_CEILING_DIRECTORIES": str(tmp_path)})
    assert [p.name for p in (tmp_path / "w").glob("*.whl")] == ["mypkg-1.4.0-py3-none-any.whl"]


def test_a_git_archive_after_a_tag(archived, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    archived.tag("v1.4.0")
    archived.commit()
    archived.commit()
    short = archived.git("rev-parse", "--short", "HEAD")
    unpacked = unpack_archive(archived, tmp_path, "HEAD", "mypkg-main")
    assert version(unpacked) == f"1.4.1.dev2+g{short}"
    assert version(unpacked, local=False) == "1.4.1.dev2"


def test_an_unfilled_archival_file_in_a_checkout_changes_nothing(archived):
    archived.tag("v1.4.0")
    assert version(archived.root) == "1.4.0"


def test_a_shallow_clone_warns_that_the_version_may_be_too_low(project, tmp_path, capsys):
    project.tag("v1.0.0")
    for _ in range(3):
        project.commit()
    clone = tmp_path / "shallow"
    run("git", "clone", "-q", "--depth", "4", project.root.as_uri(), clone, cwd=tmp_path)
    assert version(clone).startswith("1.0.1.dev3")
    assert "shallow clone" in capsys.readouterr().err
    # On a tag a shallow clone is fine, and says nothing.
    run("git", "clone", "-q", "--depth", "1", "-b", "v1.0.0", project.root.as_uri(), tmp_path / "at-tag", cwd=tmp_path)
    assert version(tmp_path / "at-tag") == "1.0.0"
    assert "shallow" not in capsys.readouterr().err


def test_a_branch_cut_before_a_release_is_quiet(project, capsys):
    project.tag("v1.0.0")
    project.git("checkout", "-q", "-b", "next")
    project.commit("on next")
    project.tag("v2.0.0")
    project.git("checkout", "-q", "main")
    project.commit("on main")
    assert version(project.root).startswith("1.0.1.dev1")
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("scheme, expected", [("patch", "2026.9.1.dev2"), ("minor", "2026.10.0.dev2"), ("post", "2026.9.0.post2")])
def test_version_schemes(project, scheme, expected):
    project.tag("v2026.9.0")
    project.commit()
    project.commit()
    assert version(project.root, version_scheme=scheme, local=False) == expected


def test_an_unknown_scheme_is_refused(make):
    project = make(settings='version-scheme = "calver"\n')
    project.tag("v1.0")
    result = project.build("--wheel", ok=False)
    assert 'version-scheme in [tool.uv-build-vcs] must be "patch", "minor" or "post"' in result.stderr


def test_the_version_file_names_the_commit(make):
    project = make(settings='version-file = "src/mypkg/_version.py"\n')
    (project.root / ".gitignore").write_text("_version.py\n")
    project.commit()
    project.tag("v1.4.0")
    project.build("--wheel")
    with zipfile.ZipFile(project.root / "dist/mypkg-1.4.0-py3-none-any.whl") as wheel:
        scope = {}
        exec(wheel.read("mypkg/_version.py"), scope)
    assert scope["commit_id"] == scope["__commit_id__"] == "g" + project.git("rev-parse", "--short", "HEAD")


def test_without_a_repository_the_advice_fits(make, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = make(git=False)
    with pytest.raises(SystemExit):
        version(plain.root)
    err = capsys.readouterr().err
    assert "set UV_BUILD_VCS_VERSION_FOR_MYPKG" in err and "Create a tag" not in err


def test_copies_left_by_killed_builds_are_removed(tmp_path):
    old, new, other = tmp_path / ".uv-build-vcs-old", tmp_path / ".uv-build-vcs-new", tmp_path / "unrelated-old"
    for folder in (old, new, other):
        (folder / "src").mkdir(parents=True)
        (folder / "src" / "a.py").write_text("x")
    week_ago = time.time() - 7 * 24 * 3600
    for folder in (old, other):
        os.utime(folder, (week_ago, week_ago))
    _remove_stale(str(tmp_path), ".uv-build-vcs-")
    assert not old.exists() and new.exists() and other.exists()


@pytest.mark.parametrize("folder", ["proj", "up"])
def test_errors_name_the_users_file_not_the_copy(monkeypatch, capsys, tmp_path, folder):
    from uv_build_vcs import _shadow

    root = tmp_path / folder
    (root / "src" / "mypkg").mkdir(parents=True)
    (root / "src" / "mypkg" / "a.py").write_text("")
    copy = tmp_path / "t" / ".uv-build-vcs-ab12cd" / "up" / folder
    monkeypatch.setattr(_shadow, "current", {"copy": str(copy), "root": str(root)})
    monkeypatch.chdir(root)
    for name, said in ((copy / "src" / "mypkg" / "a.py", f"{root / 'src' / 'mypkg' / 'a.py'} (as copied for the build)"),
                       (copy / "src" / "gone.py", f"{os.path.join('src', 'gone.py')}, which the build's copy of the project does not have"),
                       (copy.parent / "README.md", "README.md")):
        def missing(*args, name=name):
            raise FileNotFoundError(2, "No such file or directory", str(name))

        monkeypatch.setattr(_hooks, "_build", missing)
        with pytest.raises(SystemExit):
            _hooks.build_wheel("dist")
        assert said in capsys.readouterr().err


def test_a_shallow_clone_still_suggests_the_tag_prefix(make, tmp_path, capsys):
    project = make()
    project.tag("api-v1.0.0")
    project.commit()
    clone = tmp_path / "shallow-prefix"
    run("git", "clone", "-q", "--depth", "5", project.root.as_uri(), clone, cwd=tmp_path)
    with pytest.raises(SystemExit):
        version(clone)
    assert "set tag-prefix = 'api-'" in capsys.readouterr().err


def test_the_archive_of_a_release_beside_its_rc_is_the_release(archived, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    archived.git("tag", "-a", "-m", "rc", "v1.0.0rc1")
    archived.tag("v1.0.0")
    assert version(unpack_archive(archived, tmp_path, "v1.0.0", "rel")) == "1.0.0"


def test_an_archive_counts_from_the_nearest_tag_and_says_so(archived, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    archived.tag("v1.0.0")
    archived.commit("one")
    assert version(unpack_archive(archived, tmp_path, "HEAD", "after"), local=False) == "1.0.1.dev1"
    assert "counts from v1.0.0, the nearest tag" in capsys.readouterr().err


def test_an_archive_naming_another_packages_tag_explains_the_pattern(archived, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    archived.tag("api-v1.0.0")
    archived.commit("one")
    archived.tag("web-v2.0.0")
    archived.commit("two")
    with pytest.raises(SystemExit):
        version(unpack_archive(archived, tmp_path, "HEAD", "mono"), tag_prefix="api-")
    assert "names web-v2.0.0, which is not a version tag of this package" in capsys.readouterr().err


@pytest.mark.parametrize("tag, scheme, expected", [("v1.0.0.dev3", "patch", "1.0.0.dev4"), ("v1.0.0.post1", "post", "1.0.0.post2"), ("v1.4.0", "patch", "1.4.1.dev0")])
def test_a_dirty_tree_never_reads_as_its_tag(project, tag, scheme, expected):
    project.tag(tag)
    (project.root / "README.md").write_text("changed\n", encoding="utf-8")
    assert version(project.root, version_scheme=scheme, local=False) == expected


def test_local_false_drops_a_label_from_the_tag_itself(project):
    project.tag("v1.0.0+build5")
    assert version(project.root, local=False) == "1.0.0"
    assert version(project.root) == "1.0.0+build5"


def test_merging_back_a_patch_release_with_the_same_number_of_parts(project):
    project.tag("v1.5.0")
    project.git("checkout", "-q", "-b", "maint")
    project.commit("fix")
    project.tag("v1.5.1")
    project.git("checkout", "-q", "main")
    project.commit("feature")
    project.commit("feature 2")
    before = version(project.root, local=False)
    project.git("merge", "-q", "--no-ff", "-m", "merge", "maint")
    after = version(project.root, local=False)
    assert before.startswith("1.5.1.dev") and after.startswith("1.5.2.dev")
    from packaging.version import Version

    assert Version(after) > Version(before)


def test_equal_tags_count_from_the_nearest(project):
    project.tag("1.0.0")
    for i in range(5):
        project.commit(f"c{i}")
    project.tag("v1.0.0")
    project.commit("after")
    assert version(project.root, local=False) == "1.0.1.dev1"
