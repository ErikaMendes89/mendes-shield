from __future__ import annotations

import base64
import csv
import hashlib
import io
import tomllib
import zipfile
from collections.abc import Iterable, Mapping
from email.parser import Parser
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
LICENSE_PATH = ROOT / "LICENSE"
LICENSE_SHA256 = hashlib.sha256(LICENSE_PATH.read_bytes()).hexdigest()
EXPECTED_EXPRESSION = "AGPL-3.0-only"
DIST_INFO = "mendes_shield-0.0.1.dist-info"
LICENSE_IN_WHEEL = f"{DIST_INFO}/licenses/LICENSE"
APP_FILES = {"mendes_shield/__init__.py", "mendes_shield/main.py"}
WHEEL_FILES = APP_FILES | {
    f"{DIST_INFO}/METADATA",
    f"{DIST_INFO}/RECORD",
    f"{DIST_INFO}/WHEEL",
    LICENSE_IN_WHEEL,
}

# uv pip install adds these four installer records to the wheel-owned files:
# INSTALLER identifies the installer, REQUESTED marks an explicit install,
# direct_url.json records the local wheel origin (PEP 610), and uv_cache.json
# is uv's installation cache metadata. The complete set was inspected from a
# clean temporary environment using the project's locked uv version.
INSTALLER_FILES = {
    f"{DIST_INFO}/INSTALLER",
    f"{DIST_INFO}/REQUESTED",
    f"{DIST_INFO}/direct_url.json",
    f"{DIST_INFO}/uv_cache.json",
}
INSTALLED_FILES = WHEEL_FILES | INSTALLER_FILES


def check_wheel(path: Path) -> None:
    with zipfile.ZipFile(path) as wheel:
        members = [info.filename for info in wheel.infolist()]
        assert len(members) == len(set(members)), "duplicate wheel entries"
        files = set(members)
        assert WHEEL_FILES <= files, (
            f"missing required wheel entries: {sorted(WHEEL_FILES - files)}"
        )
        assert files == WHEEL_FILES, f"unexpected wheel entries: {sorted(files - WHEEL_FILES)}"

        metadata = Parser().parsestr(wheel.read(f"{DIST_INFO}/METADATA").decode())
        assert metadata["License-Expression"] == EXPECTED_EXPRESSION, "wrong license expression"
        assert metadata.get_all("License-File") == ["LICENSE"], "wrong License-File metadata"
        license_text = wheel.read(LICENSE_IN_WHEEL)
        assert hashlib.sha256(license_text).hexdigest() == LICENSE_SHA256, "license digest mismatch"
        check_record(wheel)


def check_record(wheel: zipfile.ZipFile) -> None:
    rows = list(csv.reader(io.StringIO(wheel.read(f"{DIST_INFO}/RECORD").decode())))
    recorded = {row[0]: row[1:] for row in rows}
    assert len(rows) == len(recorded), "duplicate RECORD paths"
    assert set(recorded) == WHEEL_FILES, "RECORD paths do not match the wheel inventory"
    for name in WHEEL_FILES - {f"{DIST_INFO}/RECORD"}:
        content = wheel.read(name)
        expected_hash = "sha256=" + base64.urlsafe_b64encode(
            hashlib.sha256(content).digest()
        ).decode().rstrip("=")
        assert recorded[name] == [expected_hash, str(len(content))], f"invalid RECORD entry: {name}"
    assert recorded[f"{DIST_INFO}/RECORD"] == ["", ""], "RECORD must not hash itself"


def check_installed_inventory(paths: Iterable[str]) -> None:
    members = list(paths)
    assert len(members) == len(set(members)), "duplicate installed package paths"
    actual = set(members)
    assert INSTALLED_FILES <= actual, (
        f"missing required installed files: {sorted(INSTALLED_FILES - actual)}"
    )
    assert actual == INSTALLED_FILES, (
        f"unexpected installed package files: {sorted(actual - INSTALLED_FILES)}"
    )


def make_wheel(
    path: Path,
    *,
    expression: str = EXPECTED_EXPRESSION,
    license_file: str = "LICENSE",
    omit_files: set[str] | None = None,
    extra_files: Mapping[str, bytes] | None = None,
) -> None:
    metadata = (
        "Metadata-Version: 2.4\nName: mendes-shield\nVersion: 0.0.1\n"
        f"License-Expression: {expression}\nLicense-File: {license_file}\n"
    ).encode()
    files = {
        f"{DIST_INFO}/METADATA": metadata,
        f"{DIST_INFO}/WHEEL": (
            b"Wheel-Version: 1.0\nGenerator: hatchling\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        LICENSE_IN_WHEEL: LICENSE_PATH.read_bytes(),
        "mendes_shield/__init__.py": b"",
        "mendes_shield/main.py": b"",
    }
    files.update(extra_files or {})
    omitted = omit_files or set()
    files = {name: data for name, data in files.items() if name not in omitted}
    files[f"{DIST_INFO}/RECORD"] = make_record(files)
    with zipfile.ZipFile(path, "w") as wheel:
        for name, content in files.items():
            wheel.writestr(name, content)


def make_record(files: Mapping[str, bytes]) -> bytes:
    rows = []
    for name, content in sorted(files.items()):
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
        rows.append([name, f"sha256={digest}", str(len(content))])
    rows.append([f"{DIST_INFO}/RECORD", "", ""])
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator="\n").writerows(rows)
    return output.getvalue().encode()


def materialize_installed_package(root: Path, extra: str | None = None) -> list[str]:
    for name in INSTALLED_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic installer/package file")
    if extra is not None:
        extra_path = root / extra
        extra_path.parent.mkdir(parents=True, exist_ok=True)
        extra_path.write_bytes(b"synthetic private marker")
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def test_project_declares_approved_spdx_and_license_file() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == EXPECTED_EXPRESSION
    assert project["license-files"] == ["LICENSE"]


def test_wheel_inventory_metadata_and_license_are_valid(tmp_path: Path) -> None:
    wheel = tmp_path / "valid.whl"
    make_wheel(wheel)
    check_wheel(wheel)


@pytest.mark.parametrize(
    ("extra_path", "content"),
    [
        (f"{DIST_INFO}/build-notes.txt", b"synthetic private marker"),
        (f"{DIST_INFO}/empty-marker", b""),
        (f"{DIST_INFO}/.hidden", b"hidden synthetic file"),
        (f"{DIST_INFO}/unexpected/private.txt", b"synthetic private marker"),
    ],
)
def test_wheel_rejects_any_unlisted_dist_info_file(
    tmp_path: Path, extra_path: str, content: bytes
) -> None:
    wheel = tmp_path / "extra.whl"
    # make_wheel regenerates RECORD after adding the extra entry, so rejection
    # must come from the explicit inventory assertion, not incidental RECORD damage.
    make_wheel(wheel, extra_files={extra_path: content})
    with pytest.raises(AssertionError, match="unexpected wheel entries"):
        check_wheel(wheel)


def test_wheel_rejects_missing_required_inventory_entry(tmp_path: Path) -> None:
    wheel = tmp_path / "missing.whl"
    make_wheel(wheel, omit_files={LICENSE_IN_WHEEL})
    with pytest.raises(AssertionError, match="missing required wheel entries"):
        check_wheel(wheel)


def test_wheel_rejects_duplicate_archive_entries(tmp_path: Path) -> None:
    wheel = tmp_path / "duplicate.whl"
    duplicate_path = f"{DIST_INFO}/duplicate.txt"
    make_wheel(wheel, extra_files={duplicate_path: b""})
    with zipfile.ZipFile(wheel, "a") as archive:
        # RECORD lists the unique path once and remains consistent by path;
        # the duplicate ZIP member itself is what must trigger rejection.
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr(duplicate_path, b"")
    with pytest.raises(AssertionError, match="duplicate wheel entries"):
        check_wheel(wheel)


def test_wheel_rejects_incorrect_spdx_expression(tmp_path: Path) -> None:
    wheel = tmp_path / "wrong-spdx.whl"
    make_wheel(wheel, expression="AGPL-3.0-or-later")
    with pytest.raises(AssertionError, match="wrong license expression"):
        check_wheel(wheel)


def test_wheel_rejects_incorrect_license_file_metadata(tmp_path: Path) -> None:
    wheel = tmp_path / "wrong-license-file.whl"
    make_wheel(wheel, license_file="COPYING")
    with pytest.raises(AssertionError, match="wrong License-File metadata"):
        check_wheel(wheel)


def test_wheel_rejects_modified_license_text(tmp_path: Path) -> None:
    wheel = tmp_path / "modified-license.whl"
    make_wheel(wheel, extra_files={LICENSE_IN_WHEEL: LICENSE_PATH.read_bytes() + b" altered"})
    with pytest.raises(AssertionError, match="license digest mismatch"):
        check_wheel(wheel)


def test_installed_package_accepts_only_documented_installer_inventory(tmp_path: Path) -> None:
    check_installed_inventory(materialize_installed_package(tmp_path))


@pytest.mark.parametrize(
    "extra_path",
    [
        f"{DIST_INFO}/build-notes.txt",
        f"{DIST_INFO}/empty-marker",
        f"{DIST_INFO}/.hidden/private.txt",
    ],
)
def test_installed_package_rejects_unexpected_files(tmp_path: Path, extra_path: str) -> None:
    paths = materialize_installed_package(tmp_path, extra=extra_path)
    with pytest.raises(AssertionError, match="unexpected installed package files"):
        check_installed_inventory(paths)


def test_installed_package_rejects_missing_required_file(tmp_path: Path) -> None:
    paths = materialize_installed_package(tmp_path)
    paths.remove(f"{DIST_INFO}/WHEEL")
    with pytest.raises(AssertionError, match="missing required installed files"):
        check_installed_inventory(paths)


def test_installed_package_rejects_duplicate_paths(tmp_path: Path) -> None:
    paths = materialize_installed_package(tmp_path)
    paths.append(f"{DIST_INFO}/WHEEL")
    with pytest.raises(AssertionError, match="duplicate installed package paths"):
        check_installed_inventory(paths)
