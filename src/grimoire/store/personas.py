"""A transactional catalog of immutable Grimoire persona revisions."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from grimoire.conjure.engine import ConjureEngine
from grimoire.exceptions import GrimoireError
from grimoire.personas import (
    BoundPersona,
    PersonaDraft,
    PersonaError,
    PersonaMode,
    PersonaPurpose,
    PersonaRevision,
)
from grimoire.roles import (
    MAX_ROLE_INSTRUCTION_BYTES,
    BoundRole,
    _digest,
    bind_instructions,
    describe_role,
)

if TYPE_CHECKING:
    from grimoire.api import Grimoire

_STORAGE_NAME = "personas.sqlite3"


class PersonaCatalog:
    """Manage one configured layer's personas using the effective role book."""

    def __init__(
        self, root: Path, *, book: Grimoire, origin: str, writable: bool, role_layers: frozenset[str],
    ) -> None:
        self.path = root.resolve() / _STORAGE_NAME
        self.book = book
        self.origin = origin
        self.writable = writable
        self.role_layers = role_layers

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection | None]:
        if write:
            if not self.writable:
                raise PersonaError("read_only", "The persona catalog is read-only.")
            if not self.path.parent.is_dir():
                raise PersonaError("not_found", "The configured Grimoire repository does not exist.")
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute(
                    """CREATE TABLE IF NOT EXISTS revision (
                         persona_id TEXT NOT NULL, revision INTEGER NOT NULL,
                         document TEXT NOT NULL, sha256 TEXT NOT NULL,
                         PRIMARY KEY (persona_id, revision))"""
                )
                db.execute(
                    """CREATE TABLE IF NOT EXISTS operation (
                         id TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL,
                         persona_id TEXT NOT NULL, revision INTEGER NOT NULL,
                         FOREIGN KEY (persona_id, revision) REFERENCES revision (persona_id, revision))"""
                )
                db.execute("BEGIN IMMEDIATE")
                yield db
        elif not self.path.exists():
            yield None
        else:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                ready = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='revision'",
                ).fetchone()
                yield db if ready else None

    @staticmethod
    def _decode(row) -> PersonaRevision:
        persona = PersonaRevision.model_validate_json(row[0])
        if persona.sha256 != row[1]:
            raise PersonaError("invalid_revision", "The stored persona revision has changed.")
        return persona

    def _get(self, db: sqlite3.Connection | None, persona_id: str, revision: int | None = None) -> PersonaRevision:
        row = None
        if db is not None:
            if revision is None:
                row = db.execute(
                    "SELECT document, sha256 FROM revision WHERE persona_id=? ORDER BY revision DESC LIMIT 1",
                    (persona_id,),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT document, sha256 FROM revision WHERE persona_id=? AND revision=?",
                    (persona_id, revision),
                ).fetchone()
        if row is None:
            raise PersonaError("not_found", f"Unknown persona or revision {persona_id!r}.")
        return self._decode(row)

    def get_persona(self, persona_id: str, *, revision: int | None = None) -> PersonaRevision:
        with self._connection() as db:
            return self._get(db, persona_id, revision)

    def list_personas(self, *, include_retired: bool = False) -> list[PersonaRevision]:
        """Read only the latest revisions, without compiling instructions."""
        with self._connection() as db:
            if db is None:
                return []
            rows = db.execute(
                """SELECT document, sha256 FROM revision
                   WHERE (persona_id, revision) IN
                     (SELECT persona_id, MAX(revision) FROM revision GROUP BY persona_id)"""
            )
            personas = [self._decode(row) for row in rows]
        return sorted((p for p in personas if include_retired or not p.retired),
                      key=lambda p: (p.draft.display_name.casefold(), p.persona_id))

    def _bind_mode(self, mode: PersonaMode) -> tuple[PersonaMode, BoundRole, tuple[tuple[str, str, str], ...]]:
        book = self.book
        repo = book.repo
        dependencies: dict[str, tuple[str, str, str]] = {}

        def layer_for(artifact_id: str, kind: str) -> str:
            resolve = getattr(repo, "resolve_layer", None)
            layer = resolve(artifact_id, kind) if resolve else repo.manifest.name
            if layer not in self.role_layers:
                raise ValueError(f"{artifact_id} resolves outside the admitted role layers.")
            # The owning repository may be opened standalone by the CLI and
            # under a host-selected layer name when the same persona runs.
            return "catalog" if layer == self.origin else f"layer:{layer}"

        def resolve_promptlet(reference: str):
            target = reference.removeprefix("spells/promptlets/")
            promptlet = repo.get_promptlet(target)
            dependencies[target] = (target, layer_for(target, "promptlet"), _digest(promptlet.content))
            return promptlet

        try:
            spell = repo.get_spell(mode.role_id)
            role = describe_role(spell, layer_for(mode.role_id, "spell"))
            if role.output != mode.output:
                raise ValueError("The role declares a different output contract.")
            content = ConjureEngine.archive_text(
                spell, resolve_promptlet, max_bytes=MAX_ROLE_INSTRUCTION_BYTES,
            )
            bound = bind_instructions(role, content)
        except (GrimoireError, ValueError) as exc:
            raise PersonaError("invalid_dependency", f"Cannot archive {mode.role_id}: {exc}") from exc

        lineage = tuple(dependencies[key] for key in sorted(dependencies))
        digest = _digest(lineage)
        if ((mode.role_sha256 is not None and mode.role_sha256 != bound.sha256)
                or (mode.dependencies_sha256 is not None and mode.dependencies_sha256 != digest)):
            raise PersonaError("role_changed", f"Persona role {mode.role_id} changed since inspection.")
        pinned = mode.model_copy(update={"role_sha256": bound.sha256, "dependencies_sha256": digest})
        return pinned, bound, lineage

    def preview_persona(self, draft: PersonaDraft) -> PersonaDraft:
        """Resolve and pin the draft's role inputs without publishing anything."""
        return draft.model_copy(update={"modes": tuple(self._bind_mode(mode)[0] for mode in draft.modes)})

    def bind_persona(
        self, persona_id: str, purpose: PersonaPurpose, *, expected_sha256: str | None = None,
    ) -> BoundPersona:
        """Bind current catalog metadata and exact role instructions for a new run."""
        persona = self.get_persona(persona_id)
        if expected_sha256 is not None and persona.sha256 != expected_sha256:
            raise PersonaError("persona_changed", "The persona changed since inspection.")
        if persona.retired:
            raise PersonaError("retired", "The persona is retired.")
        mode = next((mode for mode in persona.draft.modes if mode.purpose == purpose), None)
        if mode is None:
            raise PersonaError("mode_unsupported", f"The persona does not support {purpose!r}.")
        pinned, role, lineage = self._bind_mode(mode)
        return BoundPersona(persona, pinned, role, self.origin, lineage)

    def publish_persona(
        self, draft: PersonaDraft | None, *, operation_id: str, persona_id: str | None = None,
        expected_sha256: str | None = None, retire: bool = False,
    ) -> PersonaRevision:
        """Publish a single revision under compare-and-swap and idempotency."""
        if not operation_id or len(operation_id) > 128:
            raise ValueError("Supply a nonempty persona publication operation ID.")
        if (persona_id is None) != (expected_sha256 is None):
            raise ValueError("An existing persona requires its current revision digest.")
        if (retire and (draft is not None or persona_id is None)) or (not retire and draft is None):
            raise ValueError("Publish a persona draft or retire an existing persona.")
        request = _digest({
            "draft": draft.model_dump(mode="json") if draft else None,
            "persona_id": persona_id, "expected": expected_sha256, "retire": retire,
        })
        with self._connection(write=True) as db:
            assert db is not None
            saved = db.execute(
                "SELECT request_sha256, persona_id, revision FROM operation WHERE id=?", (operation_id,),
            ).fetchone()
            if saved is not None:
                if saved[0] != request:
                    raise PersonaError("operation_changed", "Publication ID already belongs to another request.")
                return self._get(db, saved[1], saved[2])
            previous = self._get(db, persona_id) if persona_id is not None else None
            if previous is not None and previous.sha256 != expected_sha256:
                raise PersonaError("persona_changed", "The persona changed since inspection.")
            if retire:
                assert previous is not None
                candidate_draft = previous.draft
            else:
                assert draft is not None
                candidate_draft = self.preview_persona(draft)
            candidate = PersonaRevision(
                persona_id=previous.persona_id if previous else uuid4().hex,
                revision=previous.revision + 1 if previous else 1,
                parent_sha256=previous.sha256 if previous else None,
                draft=candidate_draft,
                retired=retire,
            )
            db.execute("INSERT INTO revision VALUES (?, ?, ?, ?)", (
                candidate.persona_id, candidate.revision, candidate.model_dump_json(by_alias=True), candidate.sha256,
            ))
            db.execute("INSERT INTO operation VALUES (?, ?, ?, ?)", (
                operation_id, request, candidate.persona_id, candidate.revision,
            ))
            return candidate
