"""Immutable persona revisions and portable role references."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from grimoire.roles import BoundRole, _digest

PersonaPurpose = Literal["council_vote", "council_moderation", "conversation", "swarm_worker"]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
PersonaID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]+$", max_length=96)]
RoleID = Annotated[str, StringConstraints(pattern=r"^[\w.-]+(?:/[\w.-]+)+$", max_length=256)]
Route = Annotated[str, StringConstraints(
    pattern=r"^[A-Za-z0-9_.-]+:[A-Za-z0-9_.-][A-Za-z0-9_./:-]*$", max_length=256,
)]


class PersonaMode(BaseModel):
    """One eligible purpose and its suggested execution settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    purpose: PersonaPurpose
    role_id: RoleID
    output: Name
    role_sha256: Digest | None = None
    dependencies_sha256: Digest | None = None
    engine: Name | None = None
    route: Route | None = None
    effort: Name | None = None


class PersonaDraft(BaseModel):
    """User-editable metadata without a persistent identity or grants."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    description: Annotated[str, StringConstraints(max_length=2048)] = ""
    tags: tuple[Name, ...] = Field(default=(), max_length=32)
    modes: tuple[PersonaMode, ...] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def unique_metadata(self) -> PersonaDraft:
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("Persona tags must be distinct.")
        if len({mode.purpose for mode in self.modes}) != len(self.modes):
            raise ValueError("Persona purposes must be distinct.")
        return self


class PersonaRevision(BaseModel):
    """A portable, versioned persona record with exact role pins."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["grimoire.persona.v1"] = Field(default="grimoire.persona.v1", alias="schema")
    persona_id: PersonaID
    revision: Annotated[int, Field(strict=True, gt=0)]
    parent_sha256: Digest | None
    retired: Annotated[bool, Field(strict=True)] = False
    draft: PersonaDraft

    @model_validator(mode="after")
    def valid_lineage(self) -> PersonaRevision:
        if (self.revision == 1) != (self.parent_sha256 is None):
            raise ValueError("Persona revision has an invalid predecessor.")
        if any(mode.role_sha256 is None or mode.dependencies_sha256 is None for mode in self.draft.modes):
            raise ValueError("Every published persona mode requires exact role and dependency pins.")
        return self

    @property
    def sha256(self) -> str:
        return _digest(self.model_dump(mode="json", by_alias=True))


@dataclass(frozen=True)
class BoundPersona:
    persona: PersonaRevision
    mode: PersonaMode
    role: BoundRole
    origin: str
    dependencies: tuple[tuple[str, str, str], ...]


class PersonaError(ValueError):
    """A stable refusal reason for structure, catalog or binding operations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
