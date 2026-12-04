# src/grimoire/runes/policy.py
"""Canonical command policy + effect fingerprints for rune commands.

Publishes a JSON-safe policy record per command:

    {
        "version": 1,
        "effects": {...fully expanded effect descriptor...},
        "effects_confidence": "declared" | "legacy_unknown",
        "fingerprint": "<64 lowercase hex chars>",
    }

The fingerprint is a full lowercase SHA-256 over a canonical UTF-8 JSON
encoding (``sort_keys=True``, ``separators=(",", ":")``, ``ensure_ascii=False``,
``allow_nan=False``) of the normalized policy scope. It lets a consumer such as
Wairu fence a previously approved tool when the permission, effect, target or
input contract changed. It is recomputed on every call; no fingerprint supplied
by a caller is ever trusted as authority.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from grimoire.models import (
    CommandSpec,
    EffectRetryPolicy,
    EffectScheduling,
    RiskLevel,
    RuneSpec,
)
from grimoire.runes.schema import command_parameters_schema

POLICY_VERSION = 1
_FINGERPRINT_FORMAT_VERSION = 1

#: All rune mappings participate in the fingerprint: any entry can pin the
#: concrete implementation a command routes to.

_RISK_ORDER = {"none": 0, "low": 1, "medium": 2, "high": 3}


# -----------------------------------------------------------------------------
# Effect descriptor expansion
# -----------------------------------------------------------------------------


def legacy_effects_descriptor() -> dict[str, Any]:
    """Fully expanded default descriptor for commands without typed effects."""
    return {
        "version": 1,
        "kinds": ["unknown"],
        "resources": [],
        "retry": "never",
        "cancellable": False,
        "scheduling": "exclusive",
    }


def expand_effects(command: CommandSpec) -> dict[str, Any]:
    """Return the fully expanded, JSON-safe effects descriptor for a command."""
    effects = command.effects
    if effects is None:
        return legacy_effects_descriptor()
    return {
        "version": int(effects.version),
        "kinds": sorted({str(kind.value) for kind in effects.kinds}),
        "resources": [
            {"domain": domain, "argument": argument}
            for domain, argument in sorted(
                {
                    (str(resource.domain.value), str(resource.argument))
                    for resource in effects.resources
                }
            )
        ],
        "retry": str(effects.retry.value)
        if isinstance(effects.retry, EffectRetryPolicy)
        else str(effects.retry),
        "cancellable": bool(effects.cancellable),
        "scheduling": str(effects.scheduling.value)
        if isinstance(effects.scheduling, EffectScheduling)
        else str(effects.scheduling),
    }


def effects_confidence(command: CommandSpec) -> str:
    """``declared`` for typed effects, ``legacy_unknown`` for legacy commands."""
    return "declared" if command.effects is not None else "legacy_unknown"


# -----------------------------------------------------------------------------
# Normalization helpers
# -----------------------------------------------------------------------------


def _normalized_parameter_schema(command: CommandSpec) -> dict[str, Any]:
    """Copy of the provider schema with descriptions stripped and sets sorted.

    The returned schema is a fresh deep copy; the object produced by
    ``command_parameters_schema`` (and any caller-owned input) is never
    mutated. Ordered ``default`` arrays are kept exactly as supplied.
    """
    schema = command_parameters_schema(command)
    normalized = copy.deepcopy(schema)
    properties = normalized.get("properties")
    if isinstance(properties, dict):
        for name, prop in list(properties.items()):
            if not isinstance(prop, dict):
                continue
            prop.pop("description", None)
            if isinstance(prop.get("enum"), list):
                if all(isinstance(v, str) for v in prop["enum"]):
                    prop["enum"] = sorted(set(prop["enum"]))
                else:
                    prop["enum"] = sorted(
                    {json.dumps(v, sort_keys=True): v for v in prop["enum"]}.values(),
                    key=lambda v: json.dumps(v, sort_keys=True),
                )
    if isinstance(normalized.get("required"), list):
        normalized["required"] = sorted({str(name) for name in normalized["required"]})
    return normalized


def effective_command_risk(
    rune: RuneSpec, command: CommandSpec, *, parent_as_floor: bool = True
) -> RiskLevel:
    """Single effective-risk rule shared by the policy and both exporters.

    A command without its own risk level inherits the parent. For commands
    with typed effects the parent risk acts as a maximum: the effective risk
    never drops below the parent's declared risk level. Legacy commands
    (no typed effects) always override the parent, and callers may disable
    the parent floor entirely (``parent_as_floor=False``), matching the
    historical command-override behavior.
    """
    cmd_risk = command.risk_level or rune.risk_level or RiskLevel.LOW
    if (
        parent_as_floor
        and command.effects is not None
        and _RISK_ORDER.get(cmd_risk.value, 0) < _RISK_ORDER.get(rune.risk_level.value, 1)
    ):
        return rune.risk_level
    return cmd_risk


def _route_affecting_mappings(rune: RuneSpec) -> dict[str, str]:
    """Copy of all rune mappings; every entry can route a tool."""
    return {
        str(key): str(value)
        for key, value in dict(rune.mappings).items()
        if value is not None
    }


# -----------------------------------------------------------------------------
# Public API
# -----------------------------------------------------------------------------


def command_policy(rune: RuneSpec, command: CommandSpec) -> dict[str, Any]:
    """Publish a fresh, JSON-safe policy record for a rune command.

    The fingerprint is recomputed on every call over the canonical encoding of
    the policy scope. Descriptions, examples, tags, timestamps, source paths and
    caller-supplied hashes never participate.
    """
    effects = expand_effects(command)
    confidence = effects_confidence(command)
    permissions = sorted(
        {str(getattr(p, "value", p)) for p in rune.permissions}
    )
    owasp = sorted(
        {
            str(category)
            for category in (command.owasp_categories or rune.owasp_categories)
        }
    )
    approval = bool(command.requires_approval or rune.requires_approval)
    execution_target = command.execution_target

    scope: dict[str, Any] = {
        "format_version": _FINGERPRINT_FORMAT_VERSION,
        "rune_id": rune.id,
        "command": command.name,
        "rune_version": rune.version,
        "risk": effective_command_risk(rune, command).value,
        "approval": approval,
        "parameters": _normalized_parameter_schema(command),
        "permissions": permissions,
        "owasp": owasp,
        "effects": effects,
        "execution_target": str(execution_target) if execution_target else None,
        "mappings": _route_affecting_mappings(rune),
    }

    encoded = json.dumps(
        scope,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    fingerprint = hashlib.sha256(encoded).hexdigest()

    return {
        "version": POLICY_VERSION,
        "effects": effects,
        "effects_confidence": confidence,
        "fingerprint": fingerprint,
    }


__all__ = [
    "POLICY_VERSION",
    "command_policy",
    "effective_command_risk",
    "effects_confidence",
    "expand_effects",
    "legacy_effects_descriptor",
]
