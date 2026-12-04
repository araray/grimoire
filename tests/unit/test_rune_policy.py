"""Policy identity follows executable contracts across Grimoire exports."""

from copy import deepcopy

import pytest

from grimoire.api import Grimoire
from grimoire.bind.wairu import _rune_to_tool_pack, replace_wairu_runtime_runes
from grimoire.exceptions import RuneValidationError
from grimoire.runes.parser import parse_rune
from grimoire.runes.policy import command_policy
from grimoire.sync.wairu import WairuSyncer


@pytest.fixture
def read_command():
    return {
        "id": "test/inspect",
        "permissions": ["read_fs"],
        "mappings": {"custom_route": "inspect-v1"},
        "commands": [{
            "name": "inspect",
            "summary": "Read a project file",
            "params": [
                {"name": "path", "required": True, "description": "File path"},
                {"name": "columns", "type": "array", "default": ["name", "value"]},
                {"name": "format", "enum": ["brief", "long"]},
            ],
            "effects": {
                "version": 1,
                "kinds": ["read"],
                "resources": [{"domain": "workspace_path", "argument": "path"}],
                "retry": "pure",
                "scheduling": "parallel_read",
            },
        }],
    }


def fingerprint(data):
    rune = parse_rune(data)
    return command_policy(rune, rune.commands[0])["fingerprint"]


def test_policy_identity_ignores_presentation_and_unordered_sets(read_command):
    edited = deepcopy(read_command)
    command = edited["commands"][0]
    command["summary"] = "Alternate explanation"
    command["params"][0]["description"] = "Workspace file"
    command["params"][2]["enum"].reverse()
    command["params"].reverse()
    assert fingerprint(edited) == fingerprint(read_command)

    next(param for param in command["params"] if param["name"] == "columns")["default"].reverse()
    assert fingerprint(edited) != fingerprint(read_command)

    edited = deepcopy(read_command)
    edited["mappings"]["custom_route"] = "inspect-v2"
    assert fingerprint(edited) != fingerprint(read_command)


@pytest.mark.parametrize("permission", ["exec", "network", "write_fs"])
def test_parent_permissions_reject_relaxed_effects(read_command, permission):
    read_command["permissions"].append(permission)
    with pytest.raises(RuneValidationError):
        parse_rune(read_command)


def test_exports_share_the_effective_risk_and_fingerprint(read_command, grimoire_repo_dir):
    read_command["risk_level"] = "high"
    read_command["commands"][0]["risk_level"] = "low"
    rune = parse_rune(read_command)
    grimoire = Grimoire(grimoire_repo_dir)
    replace_wairu_runtime_runes(grimoire, retire=(), install=(rune,))
    digest = grimoire.get_command_policy(rune.id, "inspect")["fingerprint"]
    [tool] = grimoire.to_mcp_tool_manifest(rune.id)["tools"]
    [old_tool] = grimoire.to_mcp_tool_manifest(rune.id, include_policy=False)["tools"]
    [pack_tool] = _rune_to_tool_pack(rune)["tools"]
    [old_pack_tool] = _rune_to_tool_pack(rune, include_policy=False)["tools"]
    assert tool["inputSchema"] == old_tool["inputSchema"] == pack_tool["parameters"]
    assert tool["_meta"]["grimoire.risk_level"] == pack_tool["risk_level"] == "high"
    assert tool["_meta"]["grimoire.policy_fingerprint"] == pack_tool["policy_fingerprint"] == digest
    assert old_tool["_meta"]["grimoire.risk_level"] == old_pack_tool["risk_level"] == "low"
    assert "grimoire.policy_fingerprint" not in old_tool["_meta"]
    assert "policy_fingerprint" not in old_pack_tool


def test_wairu_sync_validates_typed_resources_before_writing(tmp_path, read_command, monkeypatch):
    effects = read_command["commands"][0]["effects"]
    tools = [{
        "name": "bad",
        "permissions": ["read_fs"],
        "commands": {"inspect": {"effects": effects}},
    }]
    sync = WairuSyncer()
    monkeypatch.setattr(sync, "discover", lambda: tools)
    result = sync.import_artifacts(tmp_path, out_dir=tmp_path)
    assert result.errors and not result.imported
    assert list(tmp_path.iterdir()) == []
