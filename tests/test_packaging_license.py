import base64
import csv
import hashlib
import io
import stat
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INFO = "mendes_shield-0.0.1.dist-info/"
RECORD = INFO + "RECORD"
WHEEL = INFO + "WHEEL"
LICENSE = INFO + "licenses/LICENSE"
METADATA = INFO + "METADATA"


def package_files() -> dict[str, bytes]:
    return {
        "mendes_shield/__init__.py": b"",
        "mendes_shield/main.py": b"",
        "mendes_shield/contracts.py": b"",
        WHEEL: b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        LICENSE: (ROOT / "LICENSE").read_bytes(),
        METADATA: (
            b"Metadata-Version: 2.4\nName: mendes-shield\nVersion: 0.0.1\n"
            b"License-Expression: AGPL-3.0-only\nLicense-File: LICENSE\n"
        ),
    }


def make_record(files: dict[str, bytes], duplicate: bool) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        writer.writerow((name, f"sha256={digest}", str(len(data))))
    writer.writerow((RECORD, "", ""))
    if duplicate:
        writer.writerow((RECORD, "", ""))
    return stream.getvalue().encode()


def verify(mode: str, path: Path, error: str | None) -> None:
    result = subprocess.run(
        [sys.executable, "-I", "scripts/check-package.py", mode, str(path)],
        cwd=ROOT,
        input=(ROOT / "pyproject.toml").read_text(),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == (1 if error else 0), result.stderr
    assert result.stderr.strip() == (error or "")


def test_project_declares_approved_spdx_and_license_file() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == "AGPL-3.0-only"
    assert project["license-files"] == ["LICENSE"]


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("W01", None),
        ("W02", "unexpected wheel entries"),
        ("W03", "unexpected wheel entries"),
        ("W04", "unexpected wheel entries"),
        ("W05", "unexpected wheel entries"),
        ("W06", "duplicate wheel entries"),
        ("W07", "missing required wheel entries"),
        ("W08", "missing required wheel entries"),
        ("W09", "wrong license expression"),
        ("W10", "wrong License-File metadata"),
        ("W11", "license digest mismatch"),
        ("W12", "duplicate RECORD paths"),
    ],
    ids=lambda value: value if isinstance(value, str) and value.startswith("W") else "",
)
def test_wheel(tmp_path: Path, case: str, error: str | None) -> None:
    files = package_files()
    extras = {
        "W02": ("build-notes.txt", b"synthetic private marker"),
        "W03": ("empty", b""),
        "W04": (".hidden", b"hidden"),
        "W05": ("other/note", b"nested"),
    }
    if case in extras:
        name, data = extras[case]
        files[INFO + name] = data
    elif case in {"W07", "W08"}:
        del files[WHEEL if case == "W07" else LICENSE]
    elif case == "W09":
        files[METADATA] = files[METADATA].replace(b"AGPL-3.0-only", b"MIT")
    elif case == "W10":
        files[METADATA] = files[METADATA].replace(b": LICENSE", b": COPYING")
    elif case == "W11":
        files[LICENSE] += b" altered"
    files[RECORD] = make_record(files, duplicate=case == "W12")
    wheel = tmp_path / "sample.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        if case == "W06":
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr(WHEEL, files[WHEEL])
    verify("wheel", wheel, error)


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("I01", None),
        ("I02", "unexpected installed files"),
        ("I03", "unexpected installed files"),
        ("I04", "unexpected installed files"),
        ("I05", "unexpected installed files"),
        ("I06", "duplicate RECORD paths"),
        ("I07", "missing required installed files"),
        ("I08", "unexpected installed files"),
    ],
    ids=lambda value: value if isinstance(value, str) and value.startswith("I") else "",
)
def test_installed(tmp_path: Path, case: str, error: str | None) -> None:
    files = package_files()
    files.update(
        {
            INFO + "INSTALLER": b"uv",
            INFO + "REQUESTED": b"",
            INFO + "direct_url.json": b'{"url":"file:///app/dist/sample.whl","archive_info":{}}',
            INFO + "uv_cache.json": b'{"env":{},"directories":{}}',
        }
    )
    if case == "I02":
        files[INFO + "extra.txt"] = b"synthetic marker"
    files[RECORD] = make_record(files, duplicate=case == "I06")
    if case == "I03":
        files[INFO + "disk-only"] = b"synthetic marker"
    elif case == "I04":
        files[INFO + "empty"] = b""
    elif case == "I05":
        files[INFO + ".hidden"] = b"hidden"
    elif case == "I07":
        del files[WHEEL]
    elif case == "I08":
        files["mendes_shield/nested/file"] = b"nested"
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    verify("installed", tmp_path, error)


@pytest.mark.parametrize("name", ["/absolute", INFO + "../note", INFO + "./WHEEL", INFO + "/WHEEL"])
def test_noncanonical_zip_name(tmp_path: Path, name: str) -> None:
    wheel = tmp_path / "path.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(name, b"")
    verify("wheel", wheel, "noncanonical wheel path")


def test_wheel_symlink(tmp_path: Path) -> None:
    wheel = tmp_path / "link.whl"
    member = zipfile.ZipInfo(WHEEL)
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(member, b"target")
    verify("wheel", wheel, "unexpected wheel entry type")


def test_installed_symlink(tmp_path: Path) -> None:
    app = tmp_path / "mendes_shield"
    app.mkdir()
    (app / "main.py").symlink_to(tmp_path / "absent")
    verify("installed", tmp_path, "unexpected installed symlink")
