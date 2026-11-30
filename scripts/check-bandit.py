"""Run the locked Bandit gate from the repository root."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def source_files(root: Path) -> set[Path]:
    def raise_error(error: OSError) -> None:
        raise error

    files = set()
    if root.is_symlink():
        raise ValueError("Linked source directory")
    for directory, directories, names in os.walk(root, onerror=raise_error):
        folder = Path(directory)
        if any((folder / child).is_symlink() for child in directories):
            raise ValueError("Linked source directory")
        for name in names:
            path = folder / name
            if name.endswith(".py"):
                if path.is_symlink() or not path.is_file():
                    raise ValueError("Expected a regular Python file")
                files.add(path)
    return files


def check_report(report: dict, expected: set[Path], status: int) -> int:
    if report["errors"] != []:
        raise ValueError("Files failed to scan")
    metrics = report["metrics"]
    if not isinstance(metrics, dict) or "_totals" not in metrics:
        raise ValueError("Missing scan metrics")
    for values in metrics.values():
        if not isinstance(values, dict) or type(values.get("loc")) is not int or values["loc"] < 0:
            raise ValueError("Invalid file metrics")
    scanned = {Path(name) for name in metrics if name != "_totals"}
    if scanned != expected:
        raise ValueError("Incomplete file coverage")

    results = report["results"]
    if not isinstance(results, list) or status != int(bool(results)):
        raise ValueError("Inconsistent scanner status")
    for issue in results:
        if (
            Path(issue["filename"]) not in expected
            or not re.fullmatch(r"B[0-9]{3}", issue["test_id"])
            or type(issue["line_number"]) is not int
            or issue["line_number"] < 1
            or issue["issue_severity"] not in ("MEDIUM", "HIGH")
            or issue["issue_confidence"] not in ("MEDIUM", "HIGH")
        ):
            raise ValueError("Invalid finding")
    print(f"Bandit: {len(scanned)} file(s) scanned, {len(results)} blocking finding(s)")
    return status


def main() -> int:
    try:
        expected = source_files(Path("src"))
        if not expected:
            print("Bandit: no Python sources")
            return 2
        scan = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "bandit",
                "-q",
                "-c",
                "pyproject.toml",
                "-r",
                "src",
                "--severity-level",
                "medium",
                "--confidence-level",
                "medium",
                "-f",
                "json",
            ],
            capture_output=True,
            check=False,
        )
        if scan.stderr or scan.returncode not in (0, 1):
            print("Bandit: scanner diagnostic or execution failure")
            return 2
        return check_report(json.loads(scan.stdout), expected, scan.returncode)
    except (OSError, ValueError, TypeError, KeyError):
        # The raw report and exceptions may contain source text or local paths.
        print("Bandit: scan failed or report incomplete")
        return 2


if __name__ == "__main__":
    sys.exit(main())
