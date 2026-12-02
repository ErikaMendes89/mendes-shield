from __future__ import annotations

import hashlib
import tomllib
import zipfile
from email.parser import Parser
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
LICENSE_PATH = ROOT / "LICENSE"
LICENSE_SHA256 = hashlib.sha256(LICENSE_PATH.read_bytes()).hexdigest()
EXPECTED_EXPRESSION = "AGPL-3.0-only"
EXPECTED_LICENSE = "mendes_shield-0.0.1.dist-info/licenses/LICENSE"
APP_FILES = {"mendes_shield/__init__.py", "mendes_shield/main.py"}
PRIVATE_NAMES = {"TASKS.md", "PROJECT_STATE.md", "docus", ".env", ".private-marker"}


def check_wheel(path: Path) -> None:
    with zipfile.ZipFile(path) as wheel:
        files = set(wheel.namelist())
        metadata_files = [name for name in files if name.endswith(".dist-info/METADATA")]
        assert len(metadata_files) == 1
        metadata = Parser().parsestr(wheel.read(metadata_files[0]).decode())
        assert metadata["License-Expression"] == EXPECTED_EXPRESSION
        assert metadata.get_all("License-File") == ["LICENSE"]
        assert EXPECTED_LICENSE in files
        license_text = wheel.read(EXPECTED_LICENSE)
        assert hashlib.sha256(license_text).hexdigest() == LICENSE_SHA256
        assert APP_FILES <= files
        assert not any(PRIVATE_NAMES.intersection(Path(name).parts) for name in files)
        assert files == APP_FILES | {name for name in files if ".dist-info/" in name}


def make_wheel(
    path: Path,
    *,
    expression: str | None,
    include_license: bool = True,
    private_file: bool = False,
) -> None:
    metadata = "Metadata-Version: 2.4\nName: mendes-shield\nVersion: 0.0.1\n"
    if expression is not None:
        metadata += f"License-Expression: {expression}\nLicense-File: LICENSE\n"
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr("mendes_shield-0.0.1.dist-info/METADATA", metadata)
        if include_license:
            wheel.write(LICENSE_PATH, EXPECTED_LICENSE)
        wheel.writestr("docus/private.md", "private") if private_file else None
        wheel.writestr("mendes_shield/main.py", "")
        wheel.writestr("mendes_shield/__init__.py", "")


def test_project_declares_approved_spdx_and_license_file() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == EXPECTED_EXPRESSION
    assert project["license-files"] == ["LICENSE"]


def test_wheel_license_metadata_and_text_are_valid(tmp_path: Path) -> None:
    wheel = tmp_path / "valid.whl"
    make_wheel(wheel, expression=EXPECTED_EXPRESSION)
    check_wheel(wheel)


@pytest.mark.parametrize(
    ("expression", "include_license"),
    [(None, True), ("AGPL-3.0-or-later", True), (EXPECTED_EXPRESSION, False)],
)
def test_wheel_rejects_missing_or_incorrect_license(
    tmp_path: Path, expression: str | None, include_license: bool
) -> None:
    wheel = tmp_path / "invalid.whl"
    make_wheel(wheel, expression=expression, include_license=include_license)
    with pytest.raises(AssertionError):
        check_wheel(wheel)


def test_wheel_rejects_private_content(tmp_path: Path) -> None:
    wheel = tmp_path / "private.whl"
    make_wheel(wheel, expression=EXPECTED_EXPRESSION, private_file=True)
    with pytest.raises(AssertionError):
        check_wheel(wheel)
