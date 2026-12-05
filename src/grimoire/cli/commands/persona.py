"""Owner-facing commands for versioned persona catalogs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import click

from grimoire.api import Grimoire
from grimoire.exceptions import GrimoireError
from grimoire.personas import PersonaDraft, PersonaError, PersonaRevision


@click.group("persona")
def persona_group() -> None:
    """Inspect and publish immutable personas in the selected repository."""


def _draft(path: Path) -> PersonaDraft:
    return PersonaDraft.model_validate_json(path.read_text(encoding="utf-8"))


def _record(persona: PersonaRevision) -> dict:
    return {**persona.model_dump(mode="json", by_alias=True), "sha256": persona.sha256}


def _guard(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except PersonaError as exc:
        raise click.ClickException(f"{exc.code}: {exc}") from exc
    except (GrimoireError, OSError, sqlite3.Error, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


def _catalog(ctx):
    return _guard(_guard(Grimoire, ctx.obj["repo_path"]).persona_catalog)


@persona_group.command("list")
@click.option("--include-retired", is_flag=True, help="Include retired personas.")
@click.pass_context
def list_personas(ctx, include_retired: bool) -> None:
    rows = _guard(_catalog(ctx).list_personas, include_retired=include_retired)
    click.echo(json.dumps([_record(row) for row in rows], indent=2, ensure_ascii=False))


@persona_group.command("show")
@click.argument("persona_id")
@click.option("--revision", type=click.IntRange(min=1), help="Read a historical revision.")
@click.pass_context
def show_persona(ctx, persona_id: str, revision: int | None) -> None:
    row = _guard(_catalog(ctx).get_persona, persona_id, revision=revision)
    click.echo(json.dumps(_record(row), indent=2, ensure_ascii=False))


@persona_group.command("preview")
@click.argument("draft", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.pass_context
def preview_persona(ctx, draft: Path) -> None:
    pinned = _guard(_catalog(ctx).preview_persona, _guard(_draft, draft))
    click.echo(pinned.model_dump_json(indent=2))


@persona_group.command("publish")
@click.argument("draft", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--id", "persona_id", help="Update an existing persona.")
@click.option("--expect", "expected_sha256", help="Require the inspected revision digest for an update.")
@click.option("--operation", "operation_id", help="Reuse this ID to reconcile an interrupted publication.")
@click.pass_context
def publish_persona(ctx, draft, persona_id, expected_sha256, operation_id) -> None:
    row = _guard(
        _catalog(ctx).publish_persona, _guard(_draft, draft), persona_id=persona_id,
        expected_sha256=expected_sha256, operation_id=operation_id or uuid4().hex,
    )
    click.echo(json.dumps(_record(row), indent=2, ensure_ascii=False))


@persona_group.command("retire")
@click.argument("persona_id")
@click.option("--expect", "expected_sha256", required=True, help="Require the inspected revision digest.")
@click.option("--operation", "operation_id", help="Reuse this ID to reconcile an interrupted retirement.")
@click.pass_context
def retire_persona(ctx, persona_id, expected_sha256, operation_id) -> None:
    row = _guard(
        _catalog(ctx).publish_persona, None, persona_id=persona_id, expected_sha256=expected_sha256,
        operation_id=operation_id or uuid4().hex, retire=True,
    )
    click.echo(json.dumps(_record(row), indent=2, ensure_ascii=False))
