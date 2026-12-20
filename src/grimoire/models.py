# src/grimoire/models.py
"""
Core data models for Grimoire.

Defines the canonical in-memory representations for all artifact types:
- Spell: prompt template with typed variables and message blocks
- Promptlet: reusable prompt component (safety rail, persona, etc.)
- Rune / CommandSpec / ParamSpec: skill contracts
- Ritual / RitualStep: multi-step prompt flows
- ConjuredPrompt: rendered output with provenance

Design Principles:
    - Pydantic v2 for validation + serialization
    - Immutable after construction (frozen models where sensible)
    - Content hashes for determinism / drift detection
    - All IDs are slash-separated paths (e.g. "engineering/bug_root_cause")
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

# =============================================================================
# ENUMERATIONS
# =============================================================================


class MessageRole(str, Enum):
    """Recognized message block roles in a spell."""

    SYSTEM = "SYSTEM"
    DEVELOPER = "DEVELOPER"
    USER = "USER"
    ASSISTANT_PREFILL = "ASSISTANT_PREFILL"


class VariableType(str, Enum):
    """Variable types supported in spell schemas."""

    STRING = "string"
    MULTILINE = "multiline"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    CHOICE = "choice"
    LIST = "list"
    JSON = "json"  # W3: parsed JSON value (dict or list)
    PATH = "path"  # W3: filesystem path (validated as Path-like string)


class VariableSensitivity(str, Enum):
    """Sensitivity classification for spell variables (W4)."""

    PUBLIC = "public"
    SECRET = "secret"


class RiskLevel(str, Enum):
    """Risk level for rune commands."""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Permission(str, Enum):
    """Semantic permissions for runes."""

    READ_FS = "read_fs"
    WRITE_FS = "write_fs"
    NETWORK = "network"
    EXEC = "exec"


class EffectKind(str, Enum):
    """Declared effect kinds for a command."""

    READ = "read"
    WRITE = "write"
    PROCESS = "process"
    NETWORK = "network"
    EXTERNAL_COMMIT = "external_commit"
    UNKNOWN = "unknown"


class EffectDomain(str, Enum):
    """Resource domain targeted by a declared effect."""

    WORKSPACE_PATH = "workspace_path"
    ENV_ID = "env_id"
    ENDPOINT = "endpoint"
    EXTERNAL_OBJECT = "external_object"


class EffectRetryPolicy(str, Enum):
    """Retry contract for a command."""

    NEVER = "never"
    PURE = "pure"
    REQUIRES_IDEMPOTENCY_KEY = "requires_idempotency_key"


class EffectScheduling(str, Enum):
    """Safety of concurrent execution for a command."""

    EXCLUSIVE = "exclusive"
    PARALLEL_READ = "parallel_read"


class RuneExportMode(str, Enum):
    """How runes are exposed when conjuring a spell."""

    NONE = "none"
    REFERENCE = "reference"
    INLINE = "inline"
    PROVIDER_TOOLS = "provider_tools"


class OutputContractType(str, Enum):
    """Supported output contract formats."""

    MARKDOWN = "markdown"
    JSON = "json"
    TEXT = "text"


class SemanticRole(str, Enum):
    """Semantic roles for spell intent blueprints."""

    AGENT = "Agent"
    PATIENT = "Patient"
    RECIPIENT = "Recipient"
    INSTRUMENT = "Instrument"
    SOURCE = "Source"
    GOAL = "Goal"
    TEMPORAL = "Temporal"
    LOCATION = "Location"
    MANNER = "Manner"
    THEME = "Theme"


class BlueprintStatus(str, Enum):
    """Lifecycle status for a semantic blueprint."""

    ACTIVE = "active"
    EXPERIMENTAL = "experimental"
    DEPRECATED = "deprecated"


# =============================================================================
# VARIABLE SCHEMA
# =============================================================================


class VariableSpec(BaseModel):
    """
    Schema for a single spell variable.

    Defines type, constraints, defaults, and interactive prompt text.
    """

    model_config = ConfigDict(extra="forbid")

    type: VariableType = VariableType.STRING
    required: bool = True
    default: Any = None
    ask: str | None = None
    description: str | None = None
    choices: list[str] | None = None  # for type=choice
    min_value: float | None = None
    max_value: float | None = None
    # W4: sensitivity classification (public variables can appear in CLI output;
    # secret variables should be redacted in provenance + logs)
    sensitivity: VariableSensitivity = VariableSensitivity.PUBLIC

    @model_validator(mode="after")
    def _validate_constraints(self) -> "VariableSpec":
        if self.type == VariableType.CHOICE and not self.choices:
            raise ValueError("Variable of type 'choice' must specify 'choices'")
        if self.default is not None:
            self.required = False
        return self


# =============================================================================
# MESSAGE BLOCK
# =============================================================================


class MessageBlock(BaseModel):
    """A rendered or raw message block within a spell."""

    model_config = ConfigDict(frozen=True)

    role: MessageRole
    content: str


# =============================================================================
# OUTPUT CONTRACT
# =============================================================================


class RubricInclude(BaseModel):
    """Reference to a rubric promptlet."""

    model_config = ConfigDict(extra="forbid")
    include: str


class OutputContract(BaseModel):
    """Output contract specifying expected format and rubrics."""

    model_config = ConfigDict(extra="forbid")

    type: OutputContractType = OutputContractType.MARKDOWN
    json_schema: dict[str, Any] | None = Field(default=None, alias="schema")
    rubric: list[str | RubricInclude] | None = None


class BlueprintParticipant(BaseModel):
    """A participant in the task scene described by a semantic blueprint."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(description="Spell-specific role label.")
    semantic_role: SemanticRole = Field(description="Role in the task scene.")
    description: str = ""


class SemanticBlueprint(BaseModel):
    """Structured representation of the task a spell addresses."""

    model_config = ConfigDict(extra="forbid")

    scene_goal: str
    participants: list[BlueprintParticipant] = Field(default_factory=list)
    action_to_complete: str
    domain: str | None = None
    keywords: list[str] = Field(default_factory=list)
    status: BlueprintStatus = BlueprintStatus.ACTIVE

    def to_retrieval_text(self) -> str:
        """Render a stable text blob suitable for procedural retrieval indexing."""
        parts = [
            f"Goal: {self.scene_goal}",
            f"Action: {self.action_to_complete}",
        ]
        if self.domain:
            parts.append(f"Domain: {self.domain}")
        for participant in self.participants:
            line = f"Participant [{participant.semantic_role.value}]: {participant.role}"
            if participant.description:
                line += f" - {participant.description}"
            parts.append(line)
        if self.keywords:
            parts.append("Keywords: " + ", ".join(self.keywords))
        return "\n".join(parts)


# =============================================================================
# RUNE EXPORT CONFIG
# =============================================================================


class RuneExportConfig(BaseModel):
    """Configuration for how runes are exported alongside a spell."""

    model_config = ConfigDict(extra="forbid")

    mode: RuneExportMode = RuneExportMode.NONE
    tags: list[str] = Field(default_factory=list)
    ids: list[str] = Field(default_factory=list)


# =============================================================================
# SPELL
# =============================================================================


class Spell(BaseModel):
    """
    A structured prompt template.

    Contains metadata, typed variable schema, message blocks
    (SYSTEM/DEVELOPER/USER/ASSISTANT_PREFILL), optional output contract,
    and optional rune dependencies.

    The `raw_blocks` field holds the unparsed template text per role,
    while `source_path` records where the spell was loaded from.
    """

    model_config = ConfigDict(extra="forbid")

    # Metadata
    id: str
    name: str
    version: str = "1.0.0"
    tags: list[str] = Field(default_factory=list)
    description: str | None = None
    license: str | None = None
    intent_description: str | None = None
    semantic_blueprint: SemanticBlueprint | None = None

    # Opaque application metadata (WS-G4).
    #
    # Grimoire stores and serves this mapping verbatim but never *interprets* it.
    # It exists so downstream applications (e.g. Convergence personas/modes) can
    # attach arbitrary structured data — colors, constraints, mode flags — to a
    # spell without grimoire growing app-specific fields. Excluded from the
    # content hash by design: ``attributes`` is metadata, not prompt body, so a
    # change to it must not register as prompt drift.
    attributes: dict[str, Any] = Field(default_factory=dict)

    # Variable schema
    variables: dict[str, VariableSpec] = Field(default_factory=dict)

    # Rune dependencies
    requires_runes: list[str] = Field(default_factory=list)
    suggests_runes: list[str] = Field(default_factory=list)
    runes_export: RuneExportConfig | None = None

    # Output contract
    output_contract: OutputContract | None = None

    # Message blocks (raw templates — not yet conjured)
    raw_blocks: list[MessageBlock] = Field(default_factory=list)

    # Provenance
    source_path: str | None = None
    content_hash: str | None = None

    @model_validator(mode="after")
    def _compute_hash(self) -> "Spell":
        """Compute content hash from raw blocks for drift detection."""
        if self.content_hash is None and self.raw_blocks:
            hasher = hashlib.sha256()
            for block in self.raw_blocks:
                hasher.update(block.role.value.encode())
                hasher.update(block.content.encode())
            object.__setattr__(self, "content_hash", hasher.hexdigest()[:16])
        return self

    def required_variables(self) -> dict[str, VariableSpec]:
        """Return only variables that are required and have no default."""
        return {k: v for k, v in self.variables.items() if v.required}

    def optional_variables(self) -> dict[str, VariableSpec]:
        """Return variables with defaults or not required."""
        return {k: v for k, v in self.variables.items() if not v.required}

    @property
    def effective_intent(self) -> str:
        """Return the primary text used for intent-based spell discovery."""
        if self.intent_description:
            return self.intent_description
        if self.semantic_blueprint is not None:
            return self.semantic_blueprint.scene_goal
        return self.description or self.name or self.id


# =============================================================================
# PROMPTLET
# =============================================================================


class Promptlet(BaseModel):
    """
    A reusable prompt component (safety rail, persona overlay, style, etc.).

    Promptlets are simple: an id and content string, loadable from files.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    content: str
    source_path: str | None = None


# =============================================================================
# RUNE & COMMAND
# =============================================================================


class ParamSpec(BaseModel):
    """Parameter specification for a rune command."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str = "string"
    required: bool = False
    default: Any = None
    description: str | None = None
    # JSON-schema-like constraints
    minimum: float | None = None
    maximum: float | None = None
    enum: list[str] | None = None
    pattern: str | None = None


def _param_from_schema(name: str, schema: Any, required: bool) -> ParamSpec:
    """A flat summary of one property of a full parameters schema: its name, type and simple constraints."""
    schema = schema if isinstance(schema, dict) else {}
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    if not isinstance(kind, str):
        kind = "json"  # a $ref, oneOf or anyOf: no single type
    enum = schema.get("enum")
    minimum, maximum = schema.get("minimum"), schema.get("maximum")
    return ParamSpec(
        name=name,
        type=kind,
        required=required,
        default=schema.get("default"),
        description=schema.get("description"),
        minimum=minimum if isinstance(minimum, (int, float)) else None,
        maximum=maximum if isinstance(maximum, (int, float)) else None,
        enum=enum if isinstance(enum, list) and all(isinstance(e, str) for e in enum) else None,
        pattern=schema.get("pattern") if isinstance(schema.get("pattern"), str) else None,
    )


class ReturnSpec(BaseModel):
    """Return type specification for a rune command."""

    model_config = ConfigDict(extra="allow")

    type: str = "object"
    properties: dict[str, Any] = Field(default_factory=dict)


class CommandExample(BaseModel):
    """Example invocation for a rune command."""

    model_config = ConfigDict(extra="forbid")

    call: dict[str, Any] = Field(default_factory=dict)
    expect: str | None = None


class EffectResource(BaseModel):
    """A declared resource touched by a command effect."""

    model_config = ConfigDict(extra="forbid")

    domain: EffectDomain
    argument: str  # declared parameter name


class CommandEffects(BaseModel):
    """Versioned, typed effect declaration attached to a command."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(strict=True)
    kinds: list[EffectKind] = Field(min_length=1)
    resources: list[EffectResource] = Field(default_factory=list)
    retry: EffectRetryPolicy = EffectRetryPolicy.NEVER
    cancellable: bool = Field(default=False, strict=True)
    scheduling: EffectScheduling = EffectScheduling.EXCLUSIVE

    @model_validator(mode="after")
    def _validate_effects(self) -> "CommandEffects":
        if self.version != 1:
            raise ValueError("effects.version must be exactly 1")
        kinds = set(self.kinds)
        if len(kinds) != len(self.kinds):
            raise ValueError("effects.kinds must not contain duplicates")
        if EffectKind.UNKNOWN in kinds and len(kinds) > 1:
            raise ValueError("effects kind 'unknown' cannot be combined with other kinds")
        return self


class CommandSpec(BaseModel):
    """
    A single command within a rune contract.

    Describes name, parameters, return schema, side effects,
    risk level, and examples.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    summary: str | None = None
    params: list[ParamSpec] = Field(default_factory=list)
    # The command's arguments as a complete JSON Schema (an object schema), for
    # contracts that the flat ``params`` cannot express: arrays and their items,
    # nested objects, ``additionalProperties``, ``$defs``/``$ref``, ``oneOf``,
    # ``format``. When set, tool schemas use it verbatim and ``params`` is
    # derived from its top-level properties (for signatures and documents);
    # giving both is an error.
    parameters: dict[str, Any] | None = None
    # Ask function-calling APIs to hold calls to the parameters schema exactly
    # (OpenAI's ``strict``); emitted in the tool schema only when true.
    strict: bool = False
    returns: ReturnSpec | None = None
    side_effects: list[str] = Field(default_factory=list)
    risk_level: RiskLevel | None = None
    owasp_categories: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    examples: list[CommandExample] = Field(default_factory=list)
    # W1: execution target hint for sync/export adapters
    execution_target: str | None = None  # "local" | "sandbox" | "remote"
    # Typed, versioned effect declaration (None = legacy/untyped)
    effects: CommandEffects | None = None

    @model_validator(mode="after")
    def _validate_effects(self) -> "CommandSpec":
        """Derive params from a full ``parameters`` schema, then enforce effect/resource contradictions."""
        if self.parameters is not None:
            if self.parameters.get("type") != "object":
                raise ValueError("parameters must be a JSON Schema of type 'object'")
            properties = self.parameters.get("properties") or {}
            if not isinstance(properties, dict):
                raise ValueError("parameters.properties must be a mapping")
            required = set(self.parameters.get("required") or [])
            derived = [_param_from_schema(name, schema, name in required) for name, schema in properties.items()]
            # params equal to the derivation are this validator's own work, seen again on revalidation.
            if self.params and self.params != derived:
                raise ValueError("give either params or parameters, not both")
            self.params = derived
        if self.effects is None:
            return self
        param_names = {param.name for param in self.params}
        for resource in self.effects.resources:
            if resource.argument not in param_names:
                raise ValueError(
                    f"effects resource argument '{resource.argument}' is not a declared parameter"
                )
        kinds = set(self.effects.kinds)
        relaxed = (
            self.effects.scheduling is EffectScheduling.PARALLEL_READ
            or self.effects.retry is EffectRetryPolicy.PURE
        )
        if relaxed and kinds != {EffectKind.READ}:
            raise ValueError(
                "parallel_read scheduling or pure retry requires effects kinds to be exactly ['read']"
            )
        return self


class RuneSpec(BaseModel):
    """
    A skill contract describing an action surface.

    Contains metadata, platform constraints, permissions,
    and a list of command specifications.
    """

    model_config = ConfigDict(extra="forbid")

    # Metadata
    id: str
    name: str
    version: str = "1.0.0"
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    owasp_categories: list[str] = Field(default_factory=list)

    # Constraints
    platforms: list[str] = Field(default_factory=lambda: ["any"])
    risk_level: RiskLevel = RiskLevel.LOW
    permissions: list[Permission] = Field(default_factory=list)
    requires_approval: bool = False

    # Commands
    commands: list[CommandSpec] = Field(default_factory=list)

    # W1: runtime mapping hints (wairu.tool_name, llmcore.activity_name, etc.)
    mappings: dict[str, str] = Field(default_factory=dict)

    # Provenance
    source_path: str | None = None
    content_hash: str | None = None

    @model_validator(mode="after")
    def _validate_effects_against_permissions(self) -> "RuneSpec":
        """Reject parallel_read/pure effects under privileged parent permissions."""
        perms = {getattr(p, "value", str(p)) for p in self.permissions}
        if perms & {"write_fs", "exec", "network"}:
            for cmd in self.commands:
                if cmd.effects is not None and (
                    cmd.effects.scheduling is EffectScheduling.PARALLEL_READ
                    or cmd.effects.retry is EffectRetryPolicy.PURE
                ):
                    raise ValueError(
                        f"command '{cmd.name}': parallel_read/pure effects are not allowed "
                        "when rune permissions include write_fs, exec or network"
                    )
        return self

    @model_validator(mode="after")
    def _compute_hash(self) -> "RuneSpec":
        """Compute content hash from commands for drift detection."""
        if self.content_hash is None and self.commands:
            hasher = hashlib.sha256()
            for cmd in self.commands:
                hasher.update(cmd.name.encode())
                if cmd.summary:
                    hasher.update(cmd.summary.encode())
            object.__setattr__(self, "content_hash", hasher.hexdigest()[:16])
        return self

    def get_command(self, name: str) -> CommandSpec | None:
        """Look up a command by name."""
        for cmd in self.commands:
            if cmd.name == name:
                return cmd
        return None


# =============================================================================
# RITUAL (Phase 3 — full model)
# =============================================================================


class RitualStep(BaseModel):
    """A single step in a ritual flow."""

    model_config = ConfigDict(extra="allow")

    id: str
    spell: str | None = None
    when: str | None = None
    # conjure config dict — recognised keys:
    #   vars.inherit (bool): pass parent context variables to this step
    #   vars.<name> (any): explicit variable overrides for this step
    #   ask_missing (bool): prompt interactively for missing required variables
    conjure: dict[str, Any] = Field(default_factory=dict)
    # output config dict — recognised keys:
    #   capture (str): name of context variable to store conjured output into
    #   format (str): "text" | "messages" (default "text")
    output: dict[str, Any] = Field(default_factory=dict)
    description: str | None = None


class Ritual(BaseModel):
    """
    A multi-step prompt flow composed of spells.

    Steps execute sequentially; ``when`` conditions gate optional steps.
    Output from one step can be captured into a named context variable and
    referenced in subsequent steps' ``when`` conditions.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    version: str = "1.0.0"
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    steps: list[RitualStep] = Field(default_factory=list)
    source_path: str | None = None


# =============================================================================
# RITUAL ASSEMBLY PLAN (dry-run output — not a Pydantic model; dataclass)
# =============================================================================


@dataclass
class RitualStepPlan:
    """Describes what a single ritual step will do (dry-run output)."""

    step_id: str
    spell_id: str | None
    spell_found: bool
    condition: str | None  # raw ``when`` expression
    inherits_vars: bool  # True if step inherits parent context variables
    explicit_vars: dict[str, str]  # explicit var overrides declared in conjure.vars
    ask_missing: bool  # True if step will prompt for missing vars
    output_capture: str | None  # name of context var to capture output into
    output_format: str  # "text" | "messages"
    description: str | None = None


@dataclass
class RitualAssemblyPlan:
    """Assembly plan for an entire ritual produced by ``RitualEvaluator.dry_run()``."""

    ritual_id: str
    ritual_name: str
    steps: list[RitualStepPlan] = dc_field(default_factory=list)
    missing_spells: list[str] = dc_field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when all referenced spells exist in the repo."""
        return not self.missing_spells


@dataclass
class ConjuredRitualStep:
    """Output of conjuring a single ritual step during ``RitualEvaluator.evaluate()``."""

    step_id: str
    spell_id: str | None
    skipped: bool  # True when ``when`` condition evaluated to False
    skip_reason: str | None  # human-readable explanation for skipping
    conjured: "ConjuredPrompt | None"  # None when skipped or no spell declared
    captured_var: str | None  # context variable name where output was stored
    captured_value: str | None  # the captured output text


# =============================================================================
# CONJURED PROMPT (render output)
# =============================================================================


class Provenance(BaseModel):
    """Provenance record for a conjured prompt."""

    model_config = ConfigDict(frozen=True)

    spell_id: str
    spell_hash: str | None = None
    variables_used: dict[str, str] = Field(default_factory=dict)
    includes_resolved: list[str] = Field(default_factory=list)
    runes_referenced: list[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ConjuredPrompt(BaseModel):
    """
    The output of conjuring a spell: rendered message blocks + provenance.

    Can be exported to provider-specific formats (OpenAI messages array, etc.).
    """

    model_config = ConfigDict(frozen=True)

    blocks: list[MessageBlock] = Field(default_factory=list)
    provenance: Provenance | None = None

    def to_messages(self, fmt: str = "openai") -> list[dict[str, str]]:
        """
        Export blocks as provider message arrays.

        Args:
            fmt: Target format — "openai" (default), "anthropic", "raw".

        Returns:
            List of {"role": ..., "content": ...} dicts.
        """
        role_map: dict[str, dict[MessageRole, str]] = {
            "openai": {
                MessageRole.SYSTEM: "system",
                MessageRole.DEVELOPER: "developer",
                MessageRole.USER: "user",
                MessageRole.ASSISTANT_PREFILL: "assistant",
            },
            "anthropic": {
                MessageRole.SYSTEM: "system",
                MessageRole.DEVELOPER: "system",
                MessageRole.USER: "user",
                MessageRole.ASSISTANT_PREFILL: "assistant",
            },
            "raw": {
                MessageRole.SYSTEM: "SYSTEM",
                MessageRole.DEVELOPER: "DEVELOPER",
                MessageRole.USER: "USER",
                MessageRole.ASSISTANT_PREFILL: "ASSISTANT_PREFILL",
            },
        }

        mapping = role_map.get(fmt, role_map["raw"])
        messages: list[dict[str, str]] = []

        for block in self.blocks:
            messages.append(
                {
                    "role": mapping.get(block.role, block.role.value),
                    "content": block.content,
                }
            )

        # Anthropic: merge consecutive system messages
        if fmt == "anthropic" and len(messages) > 1:
            merged: list[dict[str, str]] = []
            for msg in messages:
                if merged and merged[-1]["role"] == msg["role"] == "system":
                    merged[-1]["content"] += "\n\n" + msg["content"]
                else:
                    merged.append(msg)
            return merged

        return messages

    def to_text(self) -> str:
        """Render as plain text with role headers."""
        parts: list[str] = []
        for block in self.blocks:
            parts.append(f"# {block.role.value}\n{block.content}")
        return "\n\n".join(parts)


# =============================================================================
# GRIMOIRE MANIFEST
# =============================================================================


# =============================================================================
# BUNDLE (Phase 4 — composition recipes)
# =============================================================================


class BundleInject(BaseModel):
    """
    Injection points for promptlets in a bundle composition.

    Each field is a list of promptlet IDs to inject at the given position
    within the assembled spell's message blocks.
    """

    model_config = ConfigDict(extra="forbid")

    system_prepend: list[str] = Field(default_factory=list)  # prepend to SYSTEM block
    system_append: list[str] = Field(default_factory=list)   # append to SYSTEM block
    user_prepend: list[str] = Field(default_factory=list)    # prepend to USER block
    user_append: list[str] = Field(default_factory=list)     # append to USER block


class BundleVariant(BaseModel):
    """
    A named variant of a bundle for A/B testing or provider-specific tuning.

    The ``when`` dict contains context keys whose values must match for this
    variant to be selected (e.g. ``{"provider": "anthropic"}``).
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    when: dict[str, str] = Field(default_factory=dict)
    inject: BundleInject | None = None
    variable_overrides: dict[str, Any] = Field(default_factory=dict)


class Bundle(BaseModel):
    """
    A prompt composition recipe.

    Selects a base spell, applies profile overlays, injects promptlets at
    specified positions, optionally exposes a set of runes, and supports
    multiple named variants.

    Content hash is computed from ``base_template + inject + variants``
    for deterministic drift detection.
    """

    model_config = ConfigDict(extra="forbid")

    # Identity
    id: str
    name: str
    version: str = "1.0.0"
    description: str | None = None
    tags: list[str] = Field(default_factory=list)

    # Composition
    base_template: str                                     # spell ID
    overlays: list[str] = Field(default_factory=list)     # profile names
    inject: BundleInject | None = None
    tools: dict[str, list[str]] = Field(default_factory=dict)  # skill_set: [rune IDs]
    variants: list[BundleVariant] = Field(default_factory=list)

    # Provenance
    source_path: str | None = None
    content_hash: str | None = None

    @model_validator(mode="after")
    def _compute_hash(self) -> "Bundle":
        """Compute content hash from base_template + inject + variants."""
        if self.content_hash is None:
            hasher = hashlib.sha256()
            hasher.update(self.base_template.encode())
            if self.inject:
                for lst in (
                    self.inject.system_prepend,
                    self.inject.system_append,
                    self.inject.user_prepend,
                    self.inject.user_append,
                ):
                    for item in lst:
                        hasher.update(item.encode())
            for v in self.variants:
                hasher.update(v.id.encode())
            object.__setattr__(self, "content_hash", hasher.hexdigest()[:16])
        return self


# =============================================================================
# SKILL DOC (Phase 7 — knowledge skills)
# =============================================================================


class SkillDocSection(BaseModel):
    """A single section within a SkillDoc, parsed from markdown headings."""

    model_config = ConfigDict(extra="forbid")

    id: str
    heading: str
    content: str
    tags: list[str] = Field(default_factory=list)


class SkillDoc(BaseModel):
    """
    A knowledge skill document (``*.skilldoc.md``).

    Markdown file with YAML frontmatter describing domain knowledge.
    Sections are identified by headings and can be filtered by tags.
    Compatible with llmcore's SkillLoader section-filtering interface.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    version: str = "1.0.0"
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    sections: list[SkillDocSection] = Field(default_factory=list)

    # Provenance
    source_path: str | None = None
    content_hash: str | None = None

    @model_validator(mode="after")
    def _compute_hash(self) -> "SkillDoc":
        """Compute content hash from all section content."""
        if self.content_hash is None and self.sections:
            hasher = hashlib.sha256()
            for sec in self.sections:
                hasher.update(sec.id.encode())
                hasher.update(sec.content.encode())
            object.__setattr__(self, "content_hash", hasher.hexdigest()[:16])
        return self


# =============================================================================
# GRIMOIRE MANIFEST
# =============================================================================


class GrimoireManifest(BaseModel):
    """
    The grimoire.yaml manifest describing a grimoire pack/repo.
    """

    model_config = ConfigDict(extra="allow")

    name: str = "default"
    version: str = "0.1.0"
    description: str | None = None
    authors: list[str] = Field(default_factory=list)
    license: str | None = None
    tags: list[str] = Field(default_factory=list)

    # Paths (relative to repo root)
    spell_paths: list[str] = Field(default_factory=lambda: ["spells/"])
    rune_paths: list[str] = Field(default_factory=lambda: ["runes/contracts/"])
    ritual_paths: list[str] = Field(default_factory=lambda: ["rituals/"])
    profile_paths: list[str] = Field(default_factory=lambda: ["profiles/"])
    promptlet_paths: list[str] = Field(default_factory=lambda: ["spells/promptlets/"])
    bundle_paths: list[str] = Field(default_factory=lambda: ["spells/bundles/"])
    skilldoc_paths: list[str] = Field(default_factory=lambda: ["skills/docs/"])
    vars_path: str = "vars/defaults.yaml"
