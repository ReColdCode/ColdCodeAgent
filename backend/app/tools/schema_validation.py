from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

from app.models.tool import ToolParameterSchema
from app.tools.base import ToolValidationError


def validate_json_schema(value: Any, schema: ToolParameterSchema | Mapping[str, Any]) -> None:
    raw_schema = schema.model_dump() if isinstance(schema, ToolParameterSchema) else dict(schema)
    _validate(value, raw_schema, "$")


def _validate(value: Any, schema: Mapping[str, Any], path: str) -> None:
    expected_type = schema.get("type")
    if expected_type is not None:
        _validate_type(value, expected_type, path)

    enum = schema.get("enum")
    if enum is not None and value not in enum:
        raise ToolValidationError(f"{path} must be one of: {_format_enum(enum)}")

    if isinstance(value, dict):
        _validate_object(value, schema, path)
    elif isinstance(value, list):
        _validate_array(value, schema, path)
    elif isinstance(value, str):
        _validate_string(value, schema, path)
    elif isinstance(value, int) and not isinstance(value, bool):
        _validate_number(value, schema, path)
    elif isinstance(value, float):
        _validate_number(value, schema, path)


def _validate_object(value: dict[str, Any], schema: Mapping[str, Any], path: str) -> None:
    properties = schema.get("properties") or {}
    if not isinstance(properties, Mapping):
        raise ToolValidationError(f"{path}.properties must be an object")

    required = schema.get("required") or []
    for field in required:
        if field not in value or value[field] in (None, ""):
            raise ToolValidationError(f"missing required parameter: {field}")

    if schema.get("additionalProperties", True) is False:
        extra = sorted(set(value) - set(properties))
        if extra:
            raise ToolValidationError(f"unsupported parameter(s): {', '.join(extra)}")

    for field, field_schema in properties.items():
        if field not in value:
            continue
        if not isinstance(field_schema, Mapping):
            continue
        _validate(value[field], field_schema, f"{path}.{field}")


def _validate_array(value: list[Any], schema: Mapping[str, Any], path: str) -> None:
    min_items = schema.get("minItems")
    if min_items is not None and len(value) < min_items:
        raise ToolValidationError(f"{path} must contain at least {min_items} item(s)")

    max_items = schema.get("maxItems")
    if max_items is not None and len(value) > max_items:
        raise ToolValidationError(f"{path} must contain at most {max_items} item(s)")

    item_schema = schema.get("items")
    if isinstance(item_schema, Mapping):
        for index, item in enumerate(value):
            _validate(item, item_schema, f"{path}[{index}]")


def _validate_string(value: str, schema: Mapping[str, Any], path: str) -> None:
    min_length = schema.get("minLength")
    if min_length is not None and len(value) < min_length:
        raise ToolValidationError(f"{path} must be at least {min_length} character(s)")

    max_length = schema.get("maxLength")
    if max_length is not None and len(value) > max_length:
        raise ToolValidationError(f"{path} must be at most {max_length} character(s)")

    string_format = schema.get("format")
    if string_format in {"uri", "url"}:
        parsed = urlparse(value)
        if not parsed.scheme or not parsed.netloc:
            raise ToolValidationError(f"{path} must be a valid URI")


def _validate_number(value: int | float, schema: Mapping[str, Any], path: str) -> None:
    minimum = schema.get("minimum")
    if minimum is not None and value < minimum:
        raise ToolValidationError(f"{path} must be >= {minimum}")

    maximum = schema.get("maximum")
    if maximum is not None and value > maximum:
        raise ToolValidationError(f"{path} must be <= {maximum}")


def _validate_type(value: Any, expected_type: Any, path: str) -> None:
    if isinstance(expected_type, list):
        if any(_matches_type(value, item) for item in expected_type):
            return
        expected = " or ".join(str(item) for item in expected_type)
        raise ToolValidationError(f"{path} must be {expected}")

    if not _matches_type(value, expected_type):
        raise ToolValidationError(f"{path} must be {expected_type}")


def _matches_type(value: Any, expected_type: Any) -> bool:
    match expected_type:
        case "object":
            return isinstance(value, dict)
        case "array":
            return isinstance(value, list)
        case "string":
            return isinstance(value, str)
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "number":
            return (isinstance(value, int) or isinstance(value, float)) and not isinstance(
                value, bool
            )
        case "boolean":
            return isinstance(value, bool)
        case "null":
            return value is None
        case _:
            return True


def _format_enum(value: Any) -> str:
    if not isinstance(value, list):
        return str(value)
    return ", ".join(repr(item) for item in value)
