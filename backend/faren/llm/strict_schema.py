"""Translate Pydantic JSON schemas into the subset that strict ``json_schema`` mode accepts.

Strict mode wants closed objects with every property required, no ``oneOf`` and an object at the
root. Pydantic still validates the reply against the original model, so dropped constraints
(lengths, defaults) are enforced locally as before.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

STRICT_WRAPPER_KEY: str = "response"

_KEPT_KEYS: frozenset[str] = frozenset(
    {"type", "enum", "const", "description", "pattern", "minimum", "maximum", "minItems"}
    | {"maxItems", "exclusiveMinimum", "exclusiveMaximum"}
)


class NotStrictExpressibleError(ValueError):
    """The model requires free-form objects, which strict mode would force to be empty."""


def build_strict_schema(response_model: type[BaseModel]) -> dict[str, Any]:
    """Return a strict-mode schema; raise ``NotStrictExpressibleError`` if there is none."""
    source = response_model.model_json_schema()
    root = _convert(source, keep_all=True)
    if root.get("type") != "object":
        root = {
            "type": "object",
            "properties": {STRICT_WRAPPER_KEY: root},
            "required": [STRICT_WRAPPER_KEY],
            "additionalProperties": False,
        }
    defs = source.get("$defs")
    if defs:
        root["$defs"] = {name: _convert(node) for name, node in defs.items()}
    return root


def unwrap_strict_payload(payload: str) -> str:
    """Undo the root wrapper of ``build_strict_schema``; other payloads pass through unchanged."""
    try:
        data = json.loads(payload)
    except ValueError:
        return payload
    if isinstance(data, dict) and set(data) == {STRICT_WRAPPER_KEY}:
        return json.dumps(data[STRICT_WRAPPER_KEY], ensure_ascii=False)
    return payload


def _convert(node: Mapping[str, Any], *, keep_all: bool = False) -> dict[str, Any]:
    if "$ref" in node:
        return {"$ref": node["$ref"]}  # strict mode rejects siblings of $ref
    all_of = node.get("allOf")
    if isinstance(all_of, list) and len(all_of) == 1:
        return _convert(all_of[0])
    variants = node.get("anyOf") or node.get("oneOf")
    if variants:
        out: dict[str, Any] = {"anyOf": [_convert(item) for item in variants]}
        if "description" in node:
            out["description"] = node["description"]
        return out
    if not any(key in node for key in ("type", "enum", "const")):
        raise NotStrictExpressibleError("untyped value")

    out = {key: value for key, value in node.items() if key in _KEPT_KEYS}
    if node.get("type") == "array":
        prefix = node.get("prefixItems")
        if isinstance(prefix, list) and prefix and all(item == prefix[0] for item in prefix):
            out["items"] = _convert(prefix[0])  # a fixed-length tuple of one type
        else:
            out["items"] = _convert(node.get("items") or {})
    if node.get("type") == "object":
        if node.get("additionalProperties", True) is not False:
            raise NotStrictExpressibleError("free-form object")
        required = set(node.get("required", ()))
        properties: dict[str, Any] = {}
        for name, child in node.get("properties", {}).items():
            try:
                properties[name] = _convert(child)
            except NotStrictExpressibleError:
                # A field of the reply itself must never vanish: the model could not answer.
                if keep_all or name in required:
                    raise
                # Nested optional free-form field: leave it out, its local default applies.
        out["properties"] = properties
        out["required"] = list(properties)
        out["additionalProperties"] = False
    return out


__all__ = [
    "STRICT_WRAPPER_KEY",
    "NotStrictExpressibleError",
    "build_strict_schema",
    "unwrap_strict_payload",
]
