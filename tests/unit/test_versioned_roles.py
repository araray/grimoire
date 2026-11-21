from dataclasses import replace

import pytest

from grimoire import Grimoire
from grimoire.models import MessageBlock, MessageRole, Spell, VariableSpec
from grimoire.roles import bind_instructions
from grimoire.store.repo import GrimoireRepo


def test_layered_role_binds_exact_effective_instructions(tmp_path):
    roots = [("pack", tmp_path / "pack", True), ("user", tmp_path / "user", True)]
    book = Grimoire.layered(roots)
    role = Spell(
        id="review/skeptic",
        name="Reviewer",
        version="1.2.0",
        attributes={
            "grimoire_role": {"schema": "grimoire.role.v1", "output": "test.vote.v1", "effects": []}
        },
        raw_blocks=[MessageBlock(role=MessageRole.SYSTEM, content="Check omissions.")],
    )
    GrimoireRepo.load(roots[0][1], writable=True).write_spell(role)
    book.reload()
    baseline = book.bind_role(role.id)
    GrimoireRepo.load(roots[0][1], writable=True).write_spell(
        role.model_copy(update={"id": "review/critic"})
    )
    book.reload()
    assert [r.id for r in book.list_roles(output="test.vote.v1")] == ["review/critic", role.id]
    changed = role.model_copy(
        update={"raw_blocks": [MessageBlock(role=MessageRole.SYSTEM, content="Check timeouts.")]}
    )
    GrimoireRepo.load(roots[1][1], writable=True).write_spell(changed)
    book.reload()
    selected = book.bind_role(role.id)
    assert (selected.descriptor.layer, selected.instructions) == ("user", "Check timeouts.")
    assert baseline.instructions == "Check omissions." and selected.sha256 != baseline.sha256
    with pytest.raises(ValueError, match="changed"):
        book.bind_role(role.id, expected_sha256=baseline.sha256)
    assert (
        bind_instructions(
            replace(selected.descriptor, effects=("read_fs",)), selected.instructions
        ).sha256
        != selected.sha256
    )
    GrimoireRepo.load(roots[1][1], writable=True).write_spell(
        role.model_copy(update={"attributes": {}}), overwrite=True
    )
    book.reload()
    assert [r.id for r in book.list_roles()] == ["review/critic"]
    with pytest.raises(ValueError, match="supported"):
        book.bind_role(role.id)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"raw_blocks": [MessageBlock(role=MessageRole.USER, content="Question")]}, "SYSTEM"),
        ({"version": "latest"}, "version"),
        ({"id": "verifier"}, "qualified"),
        ({"variables": {"key": VariableSpec(sensitivity="secret")}}, "secret variables"),
        (
            {
                "attributes": {
                    "grimoire_role": {
                        "schema": "grimoire.role.v1",
                        "output": "vote",
                        "effects": ["unknown"],
                    }
                }
            },
            "Unknown role effect",
        ),
        ({"attributes": {"grimoire_role": {"schema": "v2"}}}, "supported"),
        ({"raw_blocks": [MessageBlock(role=MessageRole.SYSTEM, content="é" * 8193)]}, "16,384"),
    ],
)
def test_invalid_role_fails_at_binding(tmp_path, changes, error):
    book = Grimoire.layered([("roles", tmp_path / "roles", True)])
    role = Spell(
        id="test/role",
        name="Audit",
        raw_blocks=[MessageBlock(role=MessageRole.SYSTEM, content="Read")],
        attributes={
            "grimoire_role": {"schema": "grimoire.role.v1", "output": "vote", "effects": []}
        },
    )
    GrimoireRepo.load(tmp_path / "roles", writable=True).write_spell(
        role.model_copy(update=changes)
    )
    book.reload()
    with pytest.raises(ValueError, match=error):
        book.bind_role(changes.get("id", role.id))


def test_nested_promptlet_edits_change_bound_role_even_when_spell_revision_stays_fixed(tmp_path):
    from grimoire.exceptions import CircularIncludeError, IncludeError

    root = tmp_path / "pack"
    book = Grimoire.layered([("user", root, True)])
    nested = root / "spells" / "promptlets" / "checks"
    nested.mkdir(parents=True)
    (nested / "method.md").write_text('{{ include("checks/detail") }}')
    detail = nested / "detail.md"
    detail.write_text("Inspect the original marker.")
    role = Spell(
        id="review/check",
        name="Reviewer",
        version="1.0.0",
        attributes={
            "grimoire_role": {"schema": "grimoire.role.v1", "output": "vote", "effects": []}
        },
        raw_blocks=[
            MessageBlock(
                role=MessageRole.SYSTEM, content='Follow the method. {{ include("checks/method") }}'
            )
        ],
    )
    GrimoireRepo.load(root, writable=True).write_spell(role)
    book.reload()
    first = book.bind_role(role.id)
    spell_hash = book.get_spell(role.id).content_hash
    detail.write_text("Check the new marker.")
    book.reload()
    second = book.bind_role(role.id)
    assert (
        first.descriptor == second.descriptor and book.get_spell(role.id).content_hash == spell_hash
    )
    assert first.sha256 != second.sha256 and second.instructions.endswith("Check the new marker.")
    with pytest.raises(ValueError, match="changed"):
        book.bind_role(role.id, expected_sha256=first.sha256)
    detail.write_text('{{ include("checks/method") }}')
    book.reload()
    assert book.list_roles() == [first.descriptor]
    with pytest.raises(CircularIncludeError):
        book.bind_role(role.id)
    detail.unlink()
    book.reload()
    with pytest.raises(IncludeError):
        book.bind_role(role.id)
