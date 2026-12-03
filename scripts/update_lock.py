"""Write requirements.lock and requirements-dev.lock from the current environment.

Every library the project needs, directly or indirectly, is pinned to the exact
version installed in this environment (the versions the tests were run with),
together with the SHA-256 checksums PyPI publishes for the wheels that fit this
Python version and platform. pip then refuses any file whose checksum differs:

    python -m pip install --require-hashes --only-binary :all: -r requirements.lock

Source distributions are left out on purpose: installing one runs its build
code, and only wheels are allowed.

To change a version: install it in the virtual environment, run the tests, run
this script, and review the diff of the lock files before committing.

Usage:  python scripts/update_lock.py
"""

from __future__ import annotations

import json
import platform
import re
import sys
import urllib.request
from importlib import metadata
from pathlib import Path

import tomllib
from packaging.requirements import Requirement
from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
INDEX = "https://pypi.org/pypi/{name}/{version}/json"


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def closure(requirements: list[str]) -> dict[str, str]:
    """Installed versions of the given requirements and everything they need."""
    found: dict[str, str] = {}
    seen: set[tuple[str, frozenset[str]]] = set()
    queue = [Requirement(item) for item in requirements]
    while queue:
        requirement = queue.pop()
        if requirement.marker is not None and not requirement.marker.evaluate({"extra": ""}):
            continue
        key = (canonical(requirement.name), frozenset(requirement.extras))
        if key in seen:
            continue
        seen.add(key)
        distribution = metadata.distribution(requirement.name)
        if not requirement.specifier.contains(distribution.version, prereleases=True):
            raise SystemExit(
                f"{requirement.name} {distribution.version} is installed, "
                f"but the project asks for {requirement.specifier}"
            )
        found[canonical(requirement.name)] = distribution.version
        for text in distribution.requires or []:
            child = Requirement(text)
            if child.marker is None:
                queue.append(child)
                continue
            if any(child.marker.evaluate({"extra": extra}) for extra in ("", *requirement.extras)):
                child.marker = None
                queue.append(child)
    return found


def wheel_hashes(name: str, version: str, supported: set) -> list[str]:
    request = urllib.request.Request(
        INDEX.format(name=name, version=version), headers={"User-Agent": "lock-file-generator"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        files = json.load(response)["urls"]
    hashes = []
    for item in files:
        if item.get("packagetype") != "bdist_wheel":
            continue
        if item.get("yanked"):
            raise SystemExit(f"{name} {version} has been withdrawn from PyPI: {item.get('yanked_reason')}")
        _, _, _, tags = parse_wheel_filename(item["filename"])
        if supported.intersection(tags):
            hashes.append(item["digests"]["sha256"])
    if not hashes:
        raise SystemExit(f"{name} {version}: PyPI has no wheel for this Python version and platform")
    return sorted(hashes)


def write(file_name: str, purpose: str, pinned: dict[str, str], hashes: dict[str, list[str]]) -> None:
    python = f"{sys.version_info.major}.{sys.version_info.minor}"
    lines = [
        f"# {purpose}",
        f"# Exact versions and checksums for Python {python} on {platform.system()} {platform.machine()}.",
        "# Written by scripts/update_lock.py - do not edit by hand.",
        f"# Install:  python -m pip install --require-hashes --only-binary :all: -r {file_name}",
    ]
    for name in sorted(pinned):
        lines.append(f"{name}=={pinned[name]} \\")
        entries = [f"    --hash=sha256:{value}" for value in hashes[name]]
        lines.append(" \\\n".join(entries))
    (ROOT / file_name).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"{file_name}: {len(pinned)} libraries")


def main() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    runtime = closure(project["dependencies"])
    development = {**closure(project["dependencies"] + project["optional-dependencies"]["dev"])}
    supported = set(sys_tags())
    hashes = {name: wheel_hashes(name, version, supported) for name, version in sorted(development.items())}
    write("requirements.lock", "Libraries needed to run the server.", runtime, hashes)
    write("requirements-dev.lock", "Libraries needed to run the server and its tests.", development, hashes)


if __name__ == "__main__":
    main()
