import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("source", "status"),
    [
        ('HOST = "0.0.0.0"\n', 1),
        ('HOST = "127.0.0.1"\n', 0),
        ("def broken(\n", 2),
        (None, 2),
    ],
    ids=["B104", "loopback", "syntax-error", "empty"],
)
def test_bandit_gate(tmp_path: Path, source: str | None, status: int) -> None:
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    folder = tmp_path / "src" / "nested"
    folder.mkdir(parents=True)
    if source is not None:
        (folder / "sample.py").write_text(source)
    gate = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check-bandit.py")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert gate.returncode == status
    if status in (0, 1):
        assert gate.stdout.strip() == f"Bandit: 1 file(s) scanned, {status} blocking finding(s)"
    if status == 1:
        scan = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "bandit",
                "-c",
                "pyproject.toml",
                "-r",
                "src",
                "-f",
                "json",
            ],
            cwd=tmp_path,
            capture_output=True,
            check=False,
        )
        assert scan.returncode == 1
        (issue,) = json.loads(scan.stdout)["results"]
        assert issue["test_id"] == "B104"
        assert issue["filename"] == "src/nested/sample.py"
        assert issue["line_number"] == 1
        assert (issue["issue_severity"], issue["issue_confidence"]) == ("MEDIUM", "MEDIUM")


def test_incomplete_scan(tmp_path: Path) -> None:
    # Exercise the real scanner's omitted-file path in a disposable project.
    (tmp_path / "pyproject.toml").write_text('[tool.bandit]\nexclude_dirs = ["src/second.py"]\n')
    folder = tmp_path / "src"
    folder.mkdir()
    for name in ("first.py", "second.py"):
        (folder / name).write_text("VALUE = 1\n")
    gate = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check-bandit.py")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert gate.returncode == 2
    assert "report incomplete" in gate.stdout
