"""DataMind graph contracts retained from the upstream protocol module."""
from __future__ import annotations
from typing import Any,Literal
from pydantic import BaseModel,Field,field_validator
class GraphEvidence(BaseModel):
    """One independently retractable support for a relationship.

    source_id identifies the logical input; source_version identifies its
    immutable content. Locators refer to extracted text, not PDF byte offsets.
    """

    source_id: str
    source_version: str
    locator: dict[str, Any] = Field(default_factory=dict)
    method: Literal["extracted", "explicit", "inferred"] = "extracted"
    pipeline_version: str = "graph-extract-v1"

class GraphTriple(BaseModel):
    subject: str
    relation: str
    object: str
    subject_type: str = "entity"
    object_type: str = "entity"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    evidence: list[GraphEvidence] = Field(default_factory=list)

    @field_validator("subject", "relation", "object")
    @classmethod
    def nonempty_identity(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("graph identities must not be blank")
        return value

class Entity(BaseModel):
    id: str
    label: str
    type: str = "entity"
    score: float = 0.0
    properties: dict[str, Any] = Field(default_factory=dict)

class Edge(BaseModel):
    source: str
    target: str
    relation: str
    weight: float = 1.0
    properties: dict[str, Any] = Field(default_factory=dict)
    evidence: list[GraphEvidence] = Field(default_factory=list)

class GraphPath(BaseModel):
    nodes: list[str]
    edges: list[Edge]
    score: float = 0.0
