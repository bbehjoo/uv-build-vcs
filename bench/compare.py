"""Time `uv build` with uv-build-vcs and with other ways to get the version from a git tag.

    python bench/compare.py [--runs 7] [--files 20 1000] [--ours uv-build-vcs]

Needs git, uv and Python 3.10 or later. Each setup builds the same generated project, a source archive and a wheel, after one build that is not
timed and fills uv's cache. The setups take turns, so that a slow moment on the machine does not hit only one of them.
`--ours .` times this checkout instead of the release on PyPI.
"""

import argparse
import pathlib
import platform
import shutil
import statistics
import subprocess
import tempfile
import time

UV_BUILD = "uv_build>=0.13,<0.14"


def setups(ours):
    """Name: (version line, build requirements, backend, settings)."""
    dynamic = 'dynamic = ["version"]'
    return {
        "plain uv_build, fixed version": ('version = "1.2.3"', [UV_BUILD], "uv_build", ""),
        "uv-build-vcs": (dynamic, [ours, UV_BUILD], "uv_build_vcs", ""),
        "hatchling + hatch-vcs": (
            dynamic, ["hatchling", "hatch-vcs"], "hatchling.build", '[tool.hatch.version]\nsource = "vcs"\n'),
        "hatchling + uv-dynamic-versioning": (
            dynamic, ["hatchling", "uv-dynamic-versioning"], "hatchling.build",
            '[tool.hatch.version]\nsource = "uv-dynamic-versioning"\n'),
        "setuptools + setuptools-scm": (
            dynamic, ["setuptools", "setuptools-scm"], "setuptools.build_meta", "[tool.setuptools_scm]\n"),
        "pdm-backend, version from git": (
            dynamic, ["pdm-backend"], "pdm.backend", '[tool.pdm.version]\nsource = "scm"\n'),
        "poetry-core + poetry-dynamic-versioning": (
            dynamic, ["poetry-core", "poetry-dynamic-versioning"], "poetry_dynamic_versioning.backend",
            '[tool.poetry]\nversion = "0.0.0"\n\n[tool.poetry-dynamic-versioning]\nenable = true\n'),
    }


def run(*command, cwd, stdin=None):
    done = subprocess.run(command, cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        raise SystemExit(f"{' '.join(command)} failed in {cwd}\n{done.stdout}{done.stderr}")
    return done.stdout


def make_project(root, files, setup):
    version, requires, backend, settings = setup
    package = root / "src" / "demo"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    for number in range(files):
        source = f"def function_{number}(x):\n    return x + {number}\n" * 20
        (package / f"module_{number}.py").write_text(source, encoding="utf-8")
    (root / ".gitignore").write_text("dist/\nbuild/\n*.egg-info/\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\n{version}\nrequires-python = ">=3.9"\n\n'
        f'[build-system]\nrequires = {requires}\nbuild-backend = "{backend}"\n\n{settings}',
        encoding="utf-8",
    )
    run("git", "init", "-q", cwd=root)
    run("git", "add", "-A", cwd=root)
    run("git", "-c", "user.name=bench", "-c", "user.email=bench@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "-qm", "demo", cwd=root)
    run("git", "-c", "tag.gpgsign=false", "tag", "v1.2.3", cwd=root)


def build(root):
    """Seconds for one build. Stops if it did not give version 1.2.3."""
    shutil.rmtree(root / "dist", ignore_errors=True)
    start = time.perf_counter()
    run("uv", "build", cwd=root)
    seconds = time.perf_counter() - start
    for name in ("demo-1.2.3.tar.gz", "demo-1.2.3-py3-none-any.whl"):
        if not (root / "dist" / name).is_file():
            raise SystemExit(f"{root} did not build {name}")
    return seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--files", type=int, nargs="+", default=[20, 1000])
    parser.add_argument("--ours", default="uv-build-vcs")
    options = parser.parse_args()
    ours = options.ours
    if ours == ".":
        ours = "uv-build-vcs @ " + pathlib.Path(__file__).resolve().parents[1].as_uri()
    table = setups(ours)

    python = run("uv", "run", "--no-project", "python", "-c", "import platform; print(platform.python_version())", cwd=".")
    print(platform.platform(), "|", run("uv", "--version", cwd=".").strip(), "| builds on Python", python.strip())
    for name, (_, requires, _, _) in table.items():
        pins = run("uv", "pip", "compile", "-q", "--no-header", "--no-annotate", "--no-deps", "-", cwd=".",
                   stdin="\n".join(requires)).split("\n")
        print(f"  {name}: {', '.join(pin for pin in pins if pin)}")

    with tempfile.TemporaryDirectory(prefix="uv-build-vcs-bench-", ignore_cleanup_errors=True) as folder:
        for files in options.files:
            roots = {}
            for number, (name, setup) in enumerate(table.items()):
                roots[name] = pathlib.Path(folder, f"{files}-{number}")
                make_project(roots[name], files, setup)
                build(roots[name])
            seconds = {name: [] for name in roots}
            for _ in range(options.runs):
                for name, root in roots.items():
                    seconds[name].append(build(root))
            print(f"\n{files} files, {options.runs} builds each")
            for name, taken in seconds.items():
                print(f"  {name:40} median {statistics.median(taken):6.2f}s   {min(taken):.2f} to {max(taken):.2f}")


if __name__ == "__main__":
    main()
