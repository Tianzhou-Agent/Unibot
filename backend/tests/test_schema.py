import pytest

from tianzhou_agent_platform.core.errors import PlatformError
from tianzhou_agent_platform.core.schema import validate_schema, validate_value


def test_portable_json_schema_constraints_accept_valid_value() -> None:
    schema = {
        "type": "object",
        "properties": {
            "timeout": {"type": "integer", "minimum": 1, "maximum": 300},
            "script": {"type": "string", "minLength": 1, "maxLength": 20, "pattern": r"^print"},
            "tags": {
                "type": "array",
                "minItems": 1,
                "maxItems": 2,
                "items": {"type": "string"},
            },
        },
        "required": ["timeout", "script", "tags"],
        "additionalProperties": False,
    }

    validate_schema(schema, label="input")
    validate_value(
        {"timeout": 60, "script": "print('ok')", "tags": ["safe"]},
        schema,
        label="input",
    )


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"timeout": 0, "script": "print('ok')", "tags": ["safe"]}, "at least 1"),
        ({"timeout": 301, "script": "print('ok')", "tags": ["safe"]}, "at most 300"),
        ({"timeout": 60, "script": "", "tags": ["safe"]}, "at least 1"),
        ({"timeout": 60, "script": "raise Error", "tags": ["safe"]}, "required pattern"),
        ({"timeout": 60, "script": "print('ok')", "tags": []}, "at least 1"),
    ],
)
def test_portable_json_schema_constraints_reject_invalid_value(
    value: dict[str, object],
    message: str,
) -> None:
    schema = {
        "type": "object",
        "properties": {
            "timeout": {"type": "integer", "minimum": 1, "maximum": 300},
            "script": {"type": "string", "minLength": 1, "pattern": r"^print"},
            "tags": {"type": "array", "minItems": 1},
        },
    }

    with pytest.raises(PlatformError, match=message):
        validate_value(value, schema, label="input")


def test_invalid_schema_bounds_and_pattern_are_rejected() -> None:
    with pytest.raises(PlatformError, match="minLength must not exceed maxLength"):
        validate_schema(
            {"type": "string", "minLength": 5, "maxLength": 2},
            label="input",
        )
    with pytest.raises(PlatformError, match="pattern is invalid"):
        validate_schema({"type": "string", "pattern": "["}, label="input")


# --- List-valued "type" (nullable fields) --------------------------------------------------------------------------

NULLABLE = {
    "type": "object",
    "properties": {
        "kind": {"type": ["string", "null"], "enum": ["functional", "non_functional", None]},
        "limit": {"type": ["integer", "null"], "minimum": 1},
        "tags": {"type": ["array", "null"], "items": {"type": "string"}},
    },
    "required": ["kind"],
}


def test_list_valued_type_schema_is_accepted_and_bad_lists_are_rejected() -> None:
    validate_schema(NULLABLE, label="input")
    for bad in (["string", "nope"], [], ["string", "string"], ["string", 1]):
        with pytest.raises(PlatformError, match="type is not supported"):
            validate_schema({"type": bad}, label="input")


@pytest.mark.parametrize(
    "value",
    [
        {"kind": None},
        {"kind": None, "limit": None, "tags": None},
        {"kind": "functional", "limit": 3, "tags": ["a"]},
    ],
)
def test_list_valued_type_accepts_null_and_each_listed_type(value: dict[str, object]) -> None:
    validate_value(value, NULLABLE, label="input")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"kind": 5}, "input.kind must be of type string or null"),
        ({"kind": None, "limit": "3"}, "input.limit must be of type integer or null"),
        ({"kind": None, "limit": True}, "input.limit must be of type integer or null"),
        ({"kind": None, "limit": 0}, "at least 1"),
        ({"kind": None, "tags": "a"}, "input.tags must be of type array or null"),
        ({"kind": None, "tags": [1]}, r"input.tags\[0\] must be of type string"),
        ({"kind": "other"}, "not one of the allowed values"),
    ],
)
def test_list_valued_type_rejects_wrong_types(value: dict[str, object], message: str) -> None:
    with pytest.raises(PlatformError, match=message):
        validate_value(value, NULLABLE, label="input")


def test_capability_arguments_with_a_nullable_type_fail_cleanly_not_with_a_type_error() -> None:
    """The agent's pre-execution check (approvals, observation) reports a schema error, never a wrapped TypeError."""
    from unibot_agent.capability_tools import validate_capability_args
    from unibot_agent.errors import AgentError

    validate_capability_args(input_schema=NULLABLE, args={"kind": None}, function_name="mcp_tool")
    with pytest.raises(AgentError) as caught:
        validate_capability_args(input_schema=NULLABLE, args={"kind": 5}, function_name="mcp_tool")

    assert caught.value.message == "Capability mcp_tool arguments.kind must be of type string or null"
    assert not isinstance(caught.value.__cause__, TypeError)
