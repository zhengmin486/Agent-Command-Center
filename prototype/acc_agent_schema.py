"""独立 API Agent 的工具参数 JSON Schema 校验（从 minimal-agent-runtime/app/tools/registry.py 移植，纯标准库）。

只实现内置工具用到的 JSON Schema 子集：type（含类型列表）、enum、minimum/maximum、
minLength/maxLength、required、properties、additionalProperties、items/minItems/maxItems。
不引入 jsonschema 依赖。
"""
from __future__ import annotations


def _matches_type(value, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    return True


def _validate_value(value, schema: dict, path: str) -> None:
    label = path or "arguments"
    expected = schema.get("type")
    if expected is not None:
        expected_types = expected if isinstance(expected, list) else [expected]
        if not any(_matches_type(value, item) for item in expected_types):
            raise ValueError(f"Argument '{label}' must be of type {expected}")

    allowed_values = schema.get("enum")
    if allowed_values is not None and value not in allowed_values:
        raise ValueError(f"Argument '{label}' must be one of: {allowed_values}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"Argument '{label}' must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"Argument '{label}' must be <= {schema['maximum']}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ValueError(f"Argument '{label}' must be at least {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ValueError(f"Argument '{label}' must be at most {schema['maxLength']} characters")

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        missing = [name for name in required if name not in value]
        if missing:
            raise ValueError(f"Missing required argument(s): {', '.join(missing)}")
        unknown = [name for name in value if name not in properties]
        if unknown and schema.get("additionalProperties") is False:
            prefix = f" in '{path}'" if path else ""
            raise ValueError(f"Unknown argument(s){prefix}: {', '.join(unknown)}")
        for name, item in value.items():
            if name in properties:
                child_path = f"{path}.{name}" if path else name
                _validate_value(item, properties[name], child_path)

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ValueError(f"Argument '{label}' must contain at least {schema['minItems']} item(s)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ValueError(f"Argument '{label}' must contain at most {schema['maxItems']} item(s)")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                _validate_value(item, item_schema, f"{label}[{index}]")


def validate_arguments(schema: dict, arguments) -> None:
    """校验失败时抛出 ValueError（调用方转成给模型看的 ERROR 工具结果）。"""
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a JSON object")
    _validate_value(arguments, schema or {}, "")