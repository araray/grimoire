"""Versioned instruction roles carried by ordinary layered spells."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass

from grimoire.models import MessageRole, Permission, RuneExportMode, Spell, VariableSensitivity

MAX_ROLE_INSTRUCTION_BYTES = 16_384


@dataclass(frozen=True)
class RoleDescriptor:
    id: str
    name: str
    version: str
    layer: str
    output: str
    effects: tuple[str, ...]
    required_runes: tuple[str, ...]
    suggested_runes: tuple[str, ...]
    output_schema_sha256: str | None
    output_contract_sha256: str | None
    rune_export_sha256: str | None


@dataclass(frozen=True)
class BoundRole:
    descriptor: RoleDescriptor
    instructions: str
    sha256: str


def _digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def describe_role(spell: Spell, layer: str) -> RoleDescriptor:
    contract = spell.attributes.get("grimoire_role")
    if not isinstance(contract, dict) or contract.get("schema") != "grimoire.role.v1":
        raise ValueError(f"{spell.id} does not declare a supported Grimoire role")
    if set(contract) != {"schema", "output", "effects"}:
        raise ValueError(f"Unexpected or missing role contract fields on {spell.id}")
    if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", spell.id):
        raise ValueError(f"Role {spell.id} needs a qualified ID")
    output, effects = contract["output"], contract["effects"]
    if not isinstance(output, str) or not re.fullmatch(r"[\w.-]+", output):
        raise ValueError(f"Invalid output contract for {spell.id}")
    if (
        not isinstance(effects, list)
        or not all(
            isinstance(effect, str) and re.fullmatch(r"[\w.-]+", effect) for effect in effects
        )
        or len(set(effects)) != len(effects)
    ):
        raise ValueError(f"Invalid role effect declarations on {spell.id}")
    if not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}(?:[-+][\w.+-]+)?", spell.version):
        raise ValueError(f"Role {spell.id} needs a version with major, minor and patch numbers")
    if not spell.raw_blocks or any(block.role != MessageRole.SYSTEM for block in spell.raw_blocks):
        raise ValueError(f"Role {spell.id} requires SYSTEM instructions only")
    if set(effects) - {permission.value for permission in Permission}:
        raise ValueError(f"Unknown role effect on {spell.id}")
    if any(spec.sensitivity == VariableSensitivity.SECRET for spec in spell.variables.values()):
        raise ValueError(f"Archivable role {spell.id} cannot bind secret variables")
    export = spell.runes_export
    export_digest = (
        _digest(export.model_dump(mode="json"))
        if export and export.mode != RuneExportMode.NONE
        else None
    )
    schema = spell.output_contract.json_schema if spell.output_contract else None
    return RoleDescriptor(
        spell.id,
        spell.name,
        spell.version,
        layer,
        output,
        tuple(sorted(effects)),
        tuple(sorted(spell.requires_runes)),
        tuple(sorted(spell.suggests_runes)),
        _digest(schema) if schema is not None else None,
        _digest(spell.output_contract.model_dump(mode="json", by_alias=True))
        if spell.output_contract
        else None,
        export_digest,
    )


def bind_instructions(descriptor: RoleDescriptor, instructions: str) -> BoundRole:
    if not instructions.strip() or len(instructions.encode()) > MAX_ROLE_INSTRUCTION_BYTES:
        raise ValueError(f"Role {descriptor.id} needs between one and 16,384 bytes of instructions")
    digest = _digest(
        {"schema": "grimoire.role.v1", **asdict(descriptor), "instructions": instructions}
    )
    return BoundRole(descriptor, instructions, digest)
