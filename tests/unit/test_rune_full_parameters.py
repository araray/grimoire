"""A command may declare its arguments as a complete JSON Schema (``parameters``)."""

import copy

import pytest
import yaml

from grimoire.exceptions import RuneValidationError
from grimoire.runes.parser import parse_rune
from grimoire.runes.schema import command_parameters_schema, command_to_openai_tool_schema

SCHEMA = {
    "type": "object",
    "properties": {
        "customer_id": {"type": "string", "description": "The customer"},
        "lines": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {"sku": {"type": "string"}, "quantity": {"type": "integer", "minimum": 1}},
                "required": ["sku", "quantity"],
                "additionalProperties": False,
            },
        },
        "ship_by": {"type": ["string", "null"], "format": "date"},
        "address": {"$ref": "#/$defs/address"},
        "priority": {"type": "string", "enum": ["low", "high"], "default": "low"},
    },
    "required": ["customer_id", "lines"],
    "additionalProperties": False,
    "$defs": {"address": {"type": "object", "properties": {"city": {"type": "string"}}}},
}

RUNE = {
    "id": "shop/orders",
    "name": "Orders",
    "commands": [{"name": "orders_create", "summary": "Create an order.", "parameters": SCHEMA}],
}


def test_the_full_schema_reaches_the_tool_schema_unchanged() -> None:
    rune = parse_rune(yaml.safe_load(yaml.safe_dump(RUNE)))
    cmd = rune.commands[0]
    assert command_parameters_schema(cmd) == SCHEMA
    tool = command_to_openai_tool_schema(cmd, rune, function_name=cmd.name)
    assert tool == {"type": "function", "function": {"name": "orders_create", "description": "Create an order.",
                                                     "parameters": SCHEMA}}
    # A copy: a caller changing it does not change the contract.
    command_parameters_schema(cmd)["properties"].clear()
    assert command_parameters_schema(cmd) == SCHEMA


def test_params_are_derived_from_the_top_level_properties() -> None:
    cmd = parse_rune(copy.deepcopy(RUNE)).commands[0]
    params = {p.name: p for p in cmd.params}
    assert list(params) == ["customer_id", "lines", "ship_by", "address", "priority"]
    assert params["customer_id"].required and params["customer_id"].description == "The customer"
    assert params["lines"].type == "array" and params["lines"].required
    assert params["ship_by"].type == "string" and not params["ship_by"].required
    assert params["address"].type == "json"
    assert params["priority"].enum == ["low", "high"] and params["priority"].default == "low"


def test_effect_resources_may_name_a_property_of_the_full_schema() -> None:
    data = copy.deepcopy(RUNE)
    data["commands"][0]["effects"] = {"version": 1, "kinds": ["write"],
                                      "resources": [{"domain": "external_object", "argument": "customer_id"}]}
    assert parse_rune(data).commands[0].effects is not None


@pytest.mark.parametrize("change", [
    {"params": [{"name": "x"}]},
    {"parameters": {"type": "array"}},
    {"parameters": {"type": "object", "properties": ["x"]}},
])
def test_a_contradictory_or_non_object_schema_is_refused(change: dict) -> None:
    data = copy.deepcopy(RUNE)
    data["commands"][0].update(change)
    with pytest.raises(RuneValidationError):
        parse_rune(data)


def test_commands_without_parameters_are_unchanged() -> None:
    rune = parse_rune({"id": "a/b", "name": "B", "commands": [
        {"name": "go", "params": [{"name": "n", "type": "integer", "required": True}]}]})
    assert command_parameters_schema(rune.commands[0]) == {
        "type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}


def test_strict_is_carried_to_the_tool_schema_only_when_set() -> None:
    data = copy.deepcopy(RUNE)
    data["commands"].append({"name": "orders_find", "summary": "Find orders.", "strict": True,
                             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}})
    rune = parse_rune(data)
    strict, plain = (command_to_openai_tool_schema(c, rune, function_name=c.name)["function"] for c in
                     reversed(rune.commands))
    assert strict["strict"] is True and "strict" not in plain
