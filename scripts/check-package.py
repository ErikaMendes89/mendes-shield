"""Verify this project's wheel or installed files against the trusted project manifest."""

import argparse
import base64
import csv
import hashlib
import io
import os
import re
import stat
import sys
import sysconfig
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

LICENSE_SHA256 = "8486a10c4393cee1c25392769ddd3b2d6c242d6ec7928e1414efff7dfb2f07ef"
MARKER = b"MS003-SYNTHETIC-9c2e71f4"


def check_names(actual: set[str], expected: set[str], label: str) -> None:
    if expected - actual:
        raise ValueError(f"missing required {label}")
    if actual - expected:
        raise ValueError(f"unexpected {label}")


def wheel_contents(path: Path, expected: set[str]) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as wheel:
        members = wheel.infolist()
        names: set[str] = set()
        for member in members:
            name = member.orig_filename
            if name in names:
                raise ValueError("duplicate wheel entries")
            names.add(name)
            if (
                name != member.filename
                or "\\" in name
                or ":" in name
                or any(part in {"", ".", ".."} for part in name.split("/"))
            ):
                raise ValueError("noncanonical wheel path")
            file_type = stat.S_IFMT(member.external_attr >> 16)
            if file_type not in {0, stat.S_IFREG} or member.external_attr & 0x18:
                raise ValueError("unexpected wheel entry type")
        check_names(names, expected, "wheel entries")
        return {member.filename: wheel.read(member) for member in members}


def installed_contents(site: Path, expected: set[str]) -> dict[str, bytes]:
    # Only descend into the exact directories implied by the approved paths.
    directories = {str(Path(name).parent) for name in expected}
    contents: dict[str, bytes] = {}
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def visit(parent: int, folder: str) -> None:
        fd = os.open(Path(folder).name, dir_flags, dir_fd=parent)
        try:
            for name in os.listdir(fd):
                path = f"{folder}/{name}"
                mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    raise ValueError("unexpected installed symlink")
                if path in directories:
                    visit(fd, path)
                elif path in expected:
                    if not stat.S_ISREG(mode):
                        raise ValueError("unexpected installed file type")
                    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                    child = os.open(name, flags, dir_fd=fd)
                    try:
                        if not stat.S_ISREG(os.fstat(child).st_mode):
                            raise ValueError("unexpected installed file type")
                        with os.fdopen(child, "rb", closefd=False) as stream:
                            contents[path] = stream.read()
                    finally:
                        os.close(child)
                else:
                    raise ValueError("unexpected installed files")
        finally:
            os.close(fd)

    if site.absolute() != site.resolve(strict=True):
        raise ValueError("noncanonical installation root")
    root = os.open(site, dir_flags)
    try:
        for folder in sorted(directories):
            if "/" not in folder:
                visit(root, folder)
    finally:
        os.close(root)
    check_names(set(contents), expected, "installed files")
    return contents


def check_record(contents: dict[str, bytes], record: str) -> None:
    rows = csv.reader(io.StringIO(contents[record].decode("utf-8"), newline=""), strict=True)
    recorded = {}
    for row in rows:
        if len(row) != 3:
            raise ValueError("invalid RECORD row")
        name, digest, size = row
        if name in recorded:
            raise ValueError("duplicate RECORD paths")
        recorded[name] = (digest, size)
    check_names(set(recorded), set(contents), "RECORD paths")
    for name, data in contents.items():
        encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        expected = ("", "") if name == record else (f"sha256={encoded}", str(len(data)))
        if recorded[name] != expected:
            raise ValueError("invalid RECORD digest or size")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("wheel", "installed"))
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--completion-token")
    args = parser.parse_args()
    project = tomllib.load(sys.stdin.buffer)["project"]
    name, version = project["name"], project["version"]
    package = re.sub(r"[-_.]+", "_", name).lower()
    info = f"{package}-{version}.dist-info"
    expected = {
        f"{package}/__init__.py",
        f"{package}/main.py",
        f"{package}/contracts.py",
    } | {f"{info}/{file}" for file in ("METADATA", "WHEEL", "RECORD", "licenses/LICENSE")}
    if args.mode == "wheel":
        if args.path is None:
            parser.error("wheel requires an artifact path")
        contents = wheel_contents(args.path, expected)
    else:
        # uv writes these four records when explicitly installing the local wheel.
        expected.update(
            f"{info}/{f}" for f in ("INSTALLER", "REQUESTED", "direct_url.json", "uv_cache.json")
        )
        site = args.path if args.path is not None else Path(sysconfig.get_path("purelib"))
        contents = installed_contents(site, expected)
    metadata = BytesParser().parsebytes(contents[f"{info}/METADATA"])
    if metadata.get_all("Name") != [name] or metadata.get_all("Version") != [version]:
        raise ValueError("wrong distribution identity")
    if metadata.get_all("License-Expression") != ["AGPL-3.0-only"]:
        raise ValueError("wrong license expression")
    if metadata.get_all("License-File") != ["LICENSE"]:
        raise ValueError("wrong License-File metadata")
    if hashlib.sha256(contents[f"{info}/licenses/LICENSE"]).hexdigest() != LICENSE_SHA256:
        raise ValueError("license digest mismatch")
    if any(MARKER in data for data in contents.values()):
        raise ValueError("synthetic private marker")
    check_record(contents, f"{info}/RECORD")
    if args.completion_token:
        print(f"MENDES_SHIELD_VALIDATION_COMPLETE:{args.completion_token}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, csv.Error, zipfile.BadZipFile) as error:
        sys.exit(str(error))
