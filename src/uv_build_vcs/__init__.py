"""A build backend that fills in the version from git, then hands over to uv_build.

uv_build needs a fixed ``version`` in pyproject.toml. These hooks work the version out, build a throwaway
copy of the project with that version written in, and run uv_build there. Your files are never changed.
"""

from uv_build_vcs._hooks import (
    build_editable,
    build_sdist,
    build_wheel,
    get_requires_for_build_editable,
    get_requires_for_build_sdist,
    get_requires_for_build_wheel,
    prepare_metadata_for_build_editable,
    prepare_metadata_for_build_wheel,
)

__all__ = [
    "build_editable",
    "build_sdist",
    "build_wheel",
    "get_requires_for_build_editable",
    "get_requires_for_build_sdist",
    "get_requires_for_build_wheel",
    "prepare_metadata_for_build_editable",
    "prepare_metadata_for_build_wheel",
]
