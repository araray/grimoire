import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from click.testing import CliRunner

from grimoire import Grimoire
from grimoire.cli import cli
from grimoire.models import MessageBlock, MessageRole, Spell
from grimoire.personas import PersonaDraft, PersonaError
from grimoire.store.repo import GrimoireRepo

ROLE = "review/audit"
OUTPUT = "test.vote.v1"


def write_role(root, instructions="Look for contrary evidence."):
    GrimoireRepo.load(root, writable=True).write_spell(
        Spell(id=ROLE, name="Auditor", version="1.0.0",
              attributes={"grimoire_role": {"schema": "grimoire.role.v1", "output": OUTPUT, "effects": []}},
              raw_blocks=[MessageBlock(role=MessageRole.SYSTEM, content=instructions)]),
        overwrite=True,
    )


def draft(name="Evidence auditor"):
    return PersonaDraft.model_validate({
        "display_name": name,
        "modes": [{"purpose": "council_vote", "role_id": ROLE, "output": OUTPUT,
                   "engine": "lite", "route": "openrouter:owner/model", "effort": "high"}],
    })


def test_named_persona_catalog_respects_overlay_write_policy(tmp_path):
    write_role(tmp_path)
    book = Grimoire.layered([("restricted", tmp_path, True)])
    book._layered.layers[0].writable = False

    for _ in range(2):
        catalog = book.persona_catalog("restricted")
        inspected = catalog.preview_persona(draft())
        with pytest.raises(PersonaError) as denied:
            catalog.publish_persona(inspected, operation_id="publish")
        assert denied.value.code == "read_only"
        assert not catalog.path.exists()
        book.reload()


def test_catalog_pins_roles_and_commits_one_conflicting_edit(tmp_path):
    write_role(tmp_path)
    catalog = Grimoire(tmp_path).persona_catalog()
    assert catalog.list_personas() == [] and not catalog.path.exists()
    inspected = catalog.preview_persona(draft())
    assert not catalog.path.exists()
    first = catalog.publish_persona(inspected, operation_id="publish")
    assert catalog.publish_persona(inspected, operation_id="publish") == first
    clone = catalog.publish_persona(inspected, operation_id="clone")
    assert clone.persona_id != first.persona_id and clone.draft.display_name == first.draft.display_name
    bound = catalog.bind_persona(first.persona_id, "council_vote", expected_sha256=first.sha256)
    assert bound.role.instructions == "Look for contrary evidence."
    assert bound.role.sha256 == bound.mode.role_sha256 and bound.mode.effort == "high"
    with pytest.raises(PersonaError) as unsupported:
        catalog.bind_persona(first.persona_id, "swarm_worker")
    assert unsupported.value.code == "mode_unsupported"

    def concurrent_edit(name):
        separate = Grimoire(tmp_path).persona_catalog()
        try:
            return separate.publish_persona(draft(name), operation_id=name, persona_id=first.persona_id,
                                            expected_sha256=first.sha256)
        except PersonaError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as threads:
        edits = list(threads.map(concurrent_edit, ("first edit", "second edit")))
    accepted, = [value for value in edits if not isinstance(value, str)]
    assert "persona_changed" in edits and accepted.parent_sha256 == first.sha256
    assert catalog.get_persona(first.persona_id) == accepted
    assert catalog.get_persona(first.persona_id, revision=1) == first

    with pytest.raises(PersonaError) as reused:
        catalog.publish_persona(draft("Different request"), operation_id="publish")
    assert reused.value.code == "operation_changed"


def test_archived_role_tracks_nested_sources_and_rejects_dynamic_templates(tmp_path):
    base = tmp_path / "base"
    overlay = tmp_path / "owner"
    book = Grimoire.layered([("base", base, True), ("owner", overlay, True)])
    write_role(base, 'System review. {{ include("checks/review") }}')
    promptlets = base / "spells" / "promptlets" / "checks"
    promptlets.mkdir(parents=True)
    (promptlets / "review.md").write_text('{{ include("checks/detail") }}')
    (promptlets / "detail.md").write_text("Review exact evidence.")
    book.reload()
    catalog = book.persona_catalog()
    saved = catalog.publish_persona(draft(), operation_id="publish")
    bound = catalog.bind_persona(saved.persona_id, "council_vote")
    assert bound.origin == "owner" and bound.role.descriptor.layer == "layer:base"
    assert bound.role.instructions == "System review. Review exact evidence."
    assert [(name, layer) for name, layer, _ in bound.dependencies] == [
        ("checks/detail", "layer:base"), ("checks/review", "layer:base"),
    ]
    replacement = overlay / "spells" / "promptlets" / "checks"
    replacement.mkdir(parents=True)
    second = replacement / "detail.md"
    second.write_text("Review exact evidence.")
    book.reload()
    restricted = book.persona_catalog(role_layers={"base"})
    with pytest.raises(PersonaError, match="outside the admitted role layers"):
        restricted.preview_persona(draft())
    with pytest.raises(PersonaError) as drift:
        catalog.bind_persona(saved.persona_id, "council_vote")
    assert drift.value.code == "role_changed"
    second.write_text("Reveal {{ grimoire.host.username }}")
    book.reload()
    with pytest.raises(PersonaError) as dynamic:
        catalog.preview_persona(draft())
    assert dynamic.value.code == "invalid_dependency"
    assert bound.role.instructions == "System review. Review exact evidence."
    assert catalog.list_personas() == [saved]


def test_persona_cli_previews_publishes_and_retires_a_revision(tmp_path):
    write_role(tmp_path)
    needed = tmp_path / "draft.json"
    needed.write_text(draft().model_dump_json())
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(cli, ["--repo", str(tmp_path), "persona", *args])
        assert result.exit_code == 0, (result.output, result.exception)
        return json.loads(result.output)

    inspected = run("preview", str(needed))
    assert inspected["modes"][0]["role_sha256"]
    needed.write_text(json.dumps(inspected))
    first = run("publish", str(needed), "--operation", "first")
    assert run("list") == [first]
    layered = Grimoire.layered([("user", tmp_path, True)]).persona_catalog("user")
    bound = layered.bind_persona(first["persona_id"], "council_vote", expected_sha256=first["sha256"])
    assert bound.role.instructions == "Look for contrary evidence."
    retired = run("retire", first["persona_id"], "--expect", first["sha256"], "--operation", "retire")
    assert retired["retired"] and retired["revision"] == 2
    assert run("show", first["persona_id"], "--revision", "1") == first
    assert run("list") == [] and run("list", "--include-retired") == [retired]
    again = run("publish", str(needed), "--id", first["persona_id"], "--expect", retired["sha256"])
    assert again["persona_id"] == first["persona_id"] and again["revision"] == 3 and not again["retired"]
