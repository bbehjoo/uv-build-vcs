"""An editable wheel built in the copy points at the copy. Point it at the real project."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import zipfile
from pathlib import Path

from uv_build_vcs._config import fail


def repoint(wheel: Path, shadow: Path, root: Path) -> None:
    with zipfile.ZipFile(wheel) as archive:
        members = [(info, archive.read(info)) for info in archive.infolist()]

    changed: dict[str, bytes] = {}
    for index, (info, data) in enumerate(members):
        if info.filename.endswith(".pth") and "/" not in info.filename:
            fixed = _repoint_text(data.decode("utf-8"), str(shadow), str(root)).encode("utf-8")
            members[index] = (info, fixed)
            changed[info.filename] = fixed
    if not changed:
        fail("uv_build made an editable wheel in a form this version does not know. Please report this")

    for index, (info, data) in enumerate(members):
        if info.filename.endswith(".dist-info/RECORD"):
            members[index] = (info, _update_record(data.decode("utf-8"), changed).encode("utf-8"))

    temporary = wheel.with_name(wheel.name + ".tmp")
    with zipfile.ZipFile(temporary, "w") as archive:
        for info, data in members:
            archive.writestr(info, data, compress_type=info.compress_type)
    os.replace(temporary, wheel)


def _repoint_text(text: str, shadow: str, root: str) -> str:
    lines = []
    for line in text.splitlines():
        if os.path.normcase(line).startswith(os.path.normcase(shadow)):
            line = root + line[len(shadow) :]
        else:
            fail(f"the editable install would point at {line!r}, outside the project. Please report this")
        lines.append(line)
    return "\n".join(lines) + "\n"


def _update_record(record: str, changed: dict[str, bytes]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    for row in csv.reader(io.StringIO(record)):
        if row and row[0] in changed:
            data = changed[row[0]]
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            row = [row[0], f"sha256={digest}", str(len(data))]
        writer.writerow(row)
    return out.getvalue()
