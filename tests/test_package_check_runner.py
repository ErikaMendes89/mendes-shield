import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts/run-package-check.sh"
VALIDATOR = ROOT / "scripts/check-package.py"


def run_validator(tmp_path: Path, source: Path) -> subprocess.CompletedProcess[str]:
    command = [
        "bash",
        str(RUNNER),
        str(source),
        "wheel",
        "--",
        sys.executable,
        "-I",
        "--",
        str(tmp_path / "sample.whl"),
    ]
    return subprocess.run(
        command,
        input=(ROOT / "pyproject.toml").read_text(),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("absent", "Failed to read validator source"),
        ("empty", "Validator source is empty"),
        ("syntax", "Package validation command failed"),
        ("invalid", "missing required wheel entries"),
    ],
)
def test_runner_fails_closed(tmp_path: Path, case: str, expected: str) -> None:
    source = tmp_path / "validator.py"
    if case == "empty":
        source.write_bytes(b"")
    elif case == "syntax":
        source.write_text("this is not valid python !")
    elif case == "invalid":
        source.write_bytes(VALIDATOR.read_bytes())
        import zipfile

        with zipfile.ZipFile(tmp_path / "sample.whl", "w") as wheel:
            wheel.writestr("extra", b"x")
    result = run_validator(tmp_path, source)
    assert result.returncode != 0
    assert expected in result.stderr


def test_runner_rejects_partial_read_error(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cat = bin_dir / "cat"
    cat.write_text("#!/bin/sh\nprintf 'pass\\n'\nexit 7\n")
    cat.chmod(0o755)
    source = tmp_path / "source.py"
    source.write_text("pass\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    result = subprocess.run(
        [
            "bash",
            str(RUNNER),
            str(source),
            "wheel",
            "--",
            sys.executable,
            "-I",
            "--",
            str(tmp_path / "sample.whl"),
        ],
        env=env,
        input=(ROOT / "pyproject.toml").read_text(),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode != 0
    assert "Failed to read validator source" in result.stderr
