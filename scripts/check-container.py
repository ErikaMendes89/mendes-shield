"""Check the running Compose service against the exported production lock."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.request import urlopen

from packaging.markers import Marker
from packaging.utils import canonicalize_name


def output(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=30).strip()


def main() -> None:
    container = output("docker", "compose", "ps", "-q", "api")
    info = json.loads(output("docker", "inspect", container))[0]
    host = info["HostConfig"]
    assert host["ReadonlyRootfs"], "The root filesystem must be read-only"
    assert "ALL" in host["CapDrop"] and not host["CapAdd"], "Unexpected capabilities"
    assert "no-new-privileges:true" in host["SecurityOpt"], "Missing no-new-privileges"
    assert not host["Privileged"], "Unexpected privileged container"
    uid = int(output("docker", "exec", container, "id", "-u"))
    assert uid != 0, "The service runs as root"
    ports = info["NetworkSettings"]["Ports"]
    assert ports == {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}, ports
    print(f"UID {uid}, read-only root, capabilities dropped, loopback only")

    # Use the base image's pip to inspect the isolated application interpreter.
    inventory = json.loads(
        output(
            "docker",
            "exec",
            container,
            "/usr/local/bin/python",
            "-m",
            "pip",
            "--no-cache-dir",
            "--python",
            "/opt/venv/bin/python",
            "inspect",
        )
    )
    environment = inventory["environment"]
    assert (environment["sys_platform"], environment["python_version"]) == ("linux", "3.12")
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    expected = {canonicalize_name(project["name"]): project["version"]}
    for package in tomllib.loads(Path(sys.argv[1]).read_text())["packages"]:
        if "marker" not in package or Marker(package["marker"]).evaluate(environment):
            expected[canonicalize_name(package["name"])] = package["version"]
    installed = {
        canonicalize_name(item["metadata"]["name"]): item["metadata"]["version"]
        for item in inventory["installed"]
    }
    assert installed == expected, (
        f"Missing or wrong: {sorted(expected.items() - installed.items())}; "
        f"extra or wrong: {sorted(installed.items() - expected.items())}"
    )
    print(f"{len(expected) - 1} production dependencies and the project match")

    for endpoint, status in (("health", "ok"), ("ready", "ready")):
        with urlopen(f"http://127.0.0.1:8000/{endpoint}", timeout=5) as response:
            assert response.status == 200 and json.load(response) == {"status": status}, endpoint
        print(f"/{endpoint} returned 200 and the expected JSON")


if __name__ == "__main__":
    main()
