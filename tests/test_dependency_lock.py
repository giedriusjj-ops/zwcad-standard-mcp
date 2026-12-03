"""Guards against supply-chain drift: every library is pinned and hash-checked."""

from __future__ import annotations

import re
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"^(?P<name>[A-Za-z0-9._-]+)==(?P<version>[A-Za-z0-9._+!-]+)(?P<marker>\s*;.*)?$")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(file_name: str) -> dict[str, dict]:
    """Parse a pip requirements file with hashes into {name: {version, hashes}}."""
    text = (ROOT / file_name).read_text(encoding="utf-8").replace("\\\n", " ")
    entries: dict[str, dict] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        requirement, *options = re.split(r"\s+(?=--hash=)", line)
        match = PIN.match(requirement.strip())
        assert match, f"{file_name}: not an exact pin: {requirement!r}"
        hashes = [option.strip() for option in options]
        assert all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", item) for item in hashes), (file_name, line)
        entries[canonical(match["name"])] = {"version": match["version"], "hashes": hashes}
    return entries


def project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def pins(requirements: list[str]) -> dict[str, str]:
    result = {}
    for requirement in requirements:
        match = PIN.match(requirement.strip())
        assert match, f"pyproject.toml: dependency is not pinned to one exact version: {requirement!r}"
        result[canonical(match["name"])] = match["version"]
    return result


def test_direct_dependencies_are_exact_pins() -> None:
    data = project()
    assert pins(data["dependencies"])
    assert pins(data["optional-dependencies"]["dev"])


def test_every_locked_library_has_a_checksum() -> None:
    for file_name in ("requirements.lock", "requirements-dev.lock"):
        entries = read_lock(file_name)
        assert entries, file_name
        missing = [name for name, entry in entries.items() if not entry["hashes"]]
        assert not missing, f"{file_name}: no checksum for {missing}"


def test_lock_matches_the_direct_dependencies() -> None:
    data = project()
    runtime = read_lock("requirements.lock")
    for name, version in pins(data["dependencies"]).items():
        assert runtime.get(name, {}).get("version") == version, name
    development = read_lock("requirements-dev.lock")
    for name, version in pins(data["optional-dependencies"]["dev"]).items():
        assert development.get(name, {}).get("version") == version, name


def test_runtime_lock_is_part_of_the_development_lock() -> None:
    runtime = read_lock("requirements.lock")
    development = read_lock("requirements-dev.lock")
    for name, entry in runtime.items():
        assert development.get(name) == entry, name


def test_test_tools_are_not_in_the_runtime_lock() -> None:
    runtime = read_lock("requirements.lock")
    assert "pytest" not in runtime and "ruff" not in runtime


def test_install_script_downloads_only_what_the_lock_allows() -> None:
    script = (ROOT / "install.bat").read_text(encoding="utf-8").lower()
    assert "--require-hashes" in script
    assert "--only-binary" in script
    assert "requirements.lock" in script
    assert "--upgrade pip" not in script  # an unpinned download
    assert "pip install -e" not in script  # would fetch unpinned build tools


def test_loose_requirement_files_are_gone() -> None:
    for file_name in ("requirements.txt", "requirements-dev.txt"):
        assert not (ROOT / file_name).exists(), f"{file_name} lists unpinned versions"
