"""Shared data, evidence and receipt contracts for Codex-facing tools.

The contracts in this module are deliberately small.  They describe what was
stored and what evidence was retrieved; they are not an execution plan, DAG,
or operator language. Codex interacts through the graph surface and receipts.
"""
from __future__ import annotations

import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class DataSurface(str, Enum):
    """The sole user-visible graph surface."""

    GRAPH = "graph"


class ToolAccess(str, Enum):
    """Whether a tool observes or mutates a data surface."""

    READ = "read"
    WRITE = "write"
    UTILITY = "utility"


class SourceRef(BaseModel):
    """Stable provenance for one ingest source."""

    source_id: str
    kind: Literal["file", "text", "triples"]
    uri: str | None = None
    checksum: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

class SurfaceWriteResult(BaseModel):
    """Result of one concrete write into one surface."""

    surface: DataSurface
    operation: str
    status: Literal["stored", "unchanged", "failed"] = "stored"
    items_written: int = 0
    details: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class IngestReceipt(BaseModel):
    """Auditable receipt emitted after an authorized data write."""

    receipt_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    profile: str
    revision: str
    source: SourceRef
    results: list[SurfaceWriteResult]
    session_id: str | None = None
    request_id: str | None = None

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(r.status != "failed" for r in self.results)


__all__ = [
    "DataSurface",
    "ToolAccess",
    "SourceRef",
    "SurfaceWriteResult",
    "IngestReceipt",
]
