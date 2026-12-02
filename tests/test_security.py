"""Tests for the server-side controls: folder allowlist, open gate, input validation."""

from __future__ import annotations

import inspect
import os
from pathlib import Path

import pytest

from zwcad_standard_mcp.adapters.base import CadAdapter
from zwcad_standard_mcp.adapters.com import ComCadAdapter
from zwcad_standard_mcp.adapters.fake import FakeCadAdapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.errors import PathNotAllowedError, ValidationError, WriteDisabledError
from zwcad_standard_mcp.models import EntityCreateSpec
from zwcad_standard_mcp.paths import PathPolicy
from zwcad_standard_mcp.services import CadService


def build_service(
    *allowed: Path, allow_write: bool = False
) -> tuple[CadService, FakeCadAdapter]:
    adapter = FakeCadAdapter()
    settings = Settings(
        adapter="fake",
        allow_write=allow_write,
        allowed_dirs=tuple(str(item) for item in allowed),
        max_batch_size=20,
    )
    return CadService(adapter, settings), adapter


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    return allowed, outside


# --- adapter completeness -------------------------------------------------


def test_com_adapter_implements_the_whole_interface() -> None:
    # Regression: a missing method made ComCadAdapter abstract, so the server
    # could not start with the real adapter.
    assert not inspect.isabstract(ComCadAdapter)
    assert not getattr(ComCadAdapter, "__abstractmethods__", frozenset())
    assert issubclass(ComCadAdapter, CadAdapter)
    ComCadAdapter()  # constructing must not touch COM


# --- folder allowlist -----------------------------------------------------


def test_path_tools_are_refused_when_no_folder_is_allowed(tmp_path: Path) -> None:
    service, _ = build_service()
    with pytest.raises(PathNotAllowedError):
        service.scan_cad_folder(str(tmp_path))
    with pytest.raises(PathNotAllowedError):
        service.open_document(str(tmp_path / "a.dwg"))
    with pytest.raises(PathNotAllowedError):
        service.verify_export_files([str(tmp_path / "a.pdf")])
    with pytest.raises(PathNotAllowedError):
        service.plot_layouts(["Layout1"], str(tmp_path), None, "pdf")
    with pytest.raises(PathNotAllowedError):
        service.export_drawing(str(tmp_path / "a"), "DXF")


def test_paths_inside_the_allowed_folder_are_accepted(folders: tuple[Path, Path]) -> None:
    allowed, _ = folders
    service, _ = build_service(allowed)
    assert service.scan_cad_folder(str(allowed))["success"] is True
    assert service.scan_cad_folder(str(allowed / "sub"))["success"] is True


def test_paths_outside_the_allowed_folder_are_refused(folders: tuple[Path, Path]) -> None:
    allowed, outside = folders
    service, _ = build_service(allowed)
    with pytest.raises(PathNotAllowedError):
        service.scan_cad_folder(str(outside))
    with pytest.raises(PathNotAllowedError):
        service.scan_cad_folder(str(allowed / ".." / "outside"))
    # A sibling whose name merely starts with the allowed folder's name.
    with pytest.raises(PathNotAllowedError):
        service.scan_cad_folder(str(allowed) + "-other")


def test_relative_and_empty_paths_are_refused(folders: tuple[Path, Path]) -> None:
    allowed, _ = folders
    service, _ = build_service(allowed)
    with pytest.raises(ValidationError):
        service.scan_cad_folder("drawings")
    with pytest.raises(ValidationError):
        service.scan_cad_folder("")


@pytest.mark.skipif(os.name != "nt", reason="UNC paths are a Windows concept")
def test_unc_path_is_refused_without_touching_the_network(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed, _ = folders
    policy = PathPolicy([str(allowed)])

    def fail_resolve(self: Path, *args: object, **kwargs: object) -> Path:
        raise AssertionError(f"filesystem was consulted for {self}")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(PathNotAllowedError):
        policy.check(r"\\untrusted-host.invalid\share\a.dwg")


def test_link_pointing_outside_the_allowed_folder_is_refused(folders: tuple[Path, Path]) -> None:
    allowed, outside = folders
    link = allowed / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("creating symlinks is not permitted on this machine")
    service, _ = build_service(allowed)
    with pytest.raises(PathNotAllowedError):
        service.scan_cad_folder(str(link))


def test_relative_allowed_dir_is_rejected_at_startup() -> None:
    with pytest.raises(ValueError):
        PathPolicy(["drawings"])


def test_allowed_dirs_are_read_from_the_environment(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed, outside = folders
    monkeypatch.setenv("ZWCAD_MCP_ALLOWED_DIRS", f"{allowed}{os.pathsep} {outside} {os.pathsep}")
    monkeypatch.delenv("ZWCAD_MCP_ALLOW_WRITE", raising=False)
    settings = Settings.from_env()
    assert settings.allowed_dirs == (str(allowed), str(outside))
    assert settings.allow_write is False


# --- open_document --------------------------------------------------------


def test_open_document_requires_confirm(folders: tuple[Path, Path]) -> None:
    allowed, _ = folders
    service, adapter = build_service(allowed)
    target = str(allowed / "a.dwg")
    before = len(adapter.list_documents())

    assert service.open_document(target)["dry_run"] is True
    rejected = service.open_document(target, dry_run=False)
    assert rejected["allowed"] is False
    assert len(adapter.list_documents()) == before

    opened = service.open_document(target, dry_run=False, confirm=True)
    assert opened["success"] is True
    assert len(adapter.list_documents()) == before + 1


def test_open_document_refuses_non_cad_files_and_outside_paths(folders: tuple[Path, Path]) -> None:
    allowed, outside = folders
    service, _ = build_service(allowed)
    with pytest.raises(ValidationError):
        service.open_document(str(allowed / "script.lsp"), dry_run=False, confirm=True)
    with pytest.raises(PathNotAllowedError):
        service.open_document(str(outside / "a.dwg"), dry_run=False, confirm=True)


# --- save / close ---------------------------------------------------------


def test_save_needs_write_switch_allowed_folder_and_cad_extension(folders: tuple[Path, Path]) -> None:
    allowed, outside = folders

    read_only_service, _ = build_service(allowed, allow_write=False)
    with pytest.raises(WriteDisabledError):
        read_only_service.save_document(str(allowed / "a.dwg"), confirm=True)

    service, _ = build_service(allowed, allow_write=True)
    with pytest.raises(PathNotAllowedError):
        service.save_document(str(outside / "a.dwg"), confirm=True)
    with pytest.raises(ValidationError):
        service.save_document(str(allowed / "run.bat"), confirm=True)
    assert service.save_document(str(allowed / "a.dwg"), confirm=False)["success"] is False
    assert service.save_document(str(allowed / "a.dwg"), confirm=True)["success"] is True


def test_close_with_save_needs_the_write_switch() -> None:
    service, adapter = build_service()
    name = adapter.list_documents()[0]["name"]
    with pytest.raises(WriteDisabledError):
        service.close_document(name, save_changes=True, dry_run=False, confirm=True)


# --- plot / export / batch ------------------------------------------------


def test_extension_cannot_alter_the_output_path(folders: tuple[Path, Path]) -> None:
    allowed, _ = folders
    service, _ = build_service(allowed)
    for bad in ("pdf/../../x", "pdf\\..\\x", "", "a b", "x" * 9):
        with pytest.raises(ValidationError):
            service.plot_layouts(["Layout1"], str(allowed), None, bad)
        with pytest.raises(ValidationError):
            service.export_drawing(str(allowed / "out"), bad)


def test_persistent_plot_override_needs_the_write_switch(folders: tuple[Path, Path]) -> None:
    allowed, _ = folders
    service, _ = build_service(allowed, allow_write=False)
    with pytest.raises(WriteDisabledError):
        service.plot_layouts(
            ["Layout1"], str(allowed), None, "pdf",
            override_policy="persistent", dry_run=False, confirm=True,
        )
    with pytest.raises(ValidationError):
        service.plot_layouts(["Layout1"], str(allowed), None, "pdf", override_policy="whatever")


def test_batch_job_inputs_are_validated(folders: tuple[Path, Path]) -> None:
    allowed, outside = folders
    service, _ = build_service(allowed)
    inside = str(allowed / "a.dwg")

    with pytest.raises(ValidationError):
        service.create_batch_job(1, [inside], operation="run_script", output_dir=str(allowed))
    with pytest.raises(PathNotAllowedError):
        service.create_batch_job(1, [str(outside / "a.dwg")], output_dir=str(allowed))
    with pytest.raises(PathNotAllowedError):
        service.create_batch_job(1, [inside], output_dir=str(outside))
    with pytest.raises(ValidationError):
        service.create_batch_job(1, [inside], output_dir=None)
    with pytest.raises(ValidationError):
        service.create_batch_job(1, [inside], output_dir=str(allowed), config={"extension": "pdf/../x"})

    preview = service.create_batch_job(1, [inside], output_dir=str(allowed))
    assert preview["dry_run"] is True
    rejected = service.create_batch_job(1, [inside], output_dir=str(allowed), dry_run=False)
    assert rejected["allowed"] is False


# --- block names ----------------------------------------------------------


@pytest.mark.parametrize("name", [r"C:\evil\payload.dwg", r"\\host\share\x.dwg", "../x", "a/b"])
def test_block_name_cannot_be_a_file_path(name: str) -> None:
    service, _ = build_service(allow_write=True)
    with pytest.raises(ValidationError):
        service.insert_blocks([{"name": name, "insertion_point": [0, 0, 0]}])
    with pytest.raises(ValidationError):
        service.create_entities(
            [EntityCreateSpec(entity_type="block", params={"name": name, "insertion_point": [0, 0, 0]})]
        )
