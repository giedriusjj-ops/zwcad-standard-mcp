from __future__ import annotations

import os
from dataclasses import dataclass


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_dirs(value: str | None) -> tuple[str, ...]:
    """Split an os.pathsep-separated list of folders (';' on Windows)."""
    if not value:
        return ()
    return tuple(part.strip().strip('"') for part in value.split(os.pathsep) if part.strip().strip('"'))


@dataclass(frozen=True)
class Settings:
    prog_id: str = "ZWCAD.Application"
    allow_write: bool = False
    allowed_dirs: tuple[str, ...] = ()
    auto_start_cad: bool = False
    max_query_results: int = 500
    max_batch_size: int = 200
    transport: str = "stdio"
    adapter: str = "com"
    log_level: str = "INFO"
    tool_set: str = "all"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            prog_id=os.getenv("ZWCAD_MCP_PROG_ID", "ZWCAD.Application"),
            allow_write=_as_bool(os.getenv("ZWCAD_MCP_ALLOW_WRITE"), False),
            allowed_dirs=_as_dirs(os.getenv("ZWCAD_MCP_ALLOWED_DIRS")),
            auto_start_cad=_as_bool(os.getenv("ZWCAD_MCP_AUTO_START"), False),
            max_query_results=max(1, int(os.getenv("ZWCAD_MCP_MAX_QUERY_RESULTS", "500"))),
            max_batch_size=max(1, int(os.getenv("ZWCAD_MCP_MAX_BATCH_SIZE", "200"))),
            transport=os.getenv("ZWCAD_MCP_TRANSPORT", "stdio").strip().lower(),
            adapter=os.getenv("ZWCAD_MCP_ADAPTER", "com").strip().lower(),
            log_level=os.getenv("ZWCAD_MCP_LOG_LEVEL", "INFO").strip().upper(),
            tool_set=os.getenv("ZWCAD_MCP_TOOLS", "all").strip().lower() or "all",
        )
