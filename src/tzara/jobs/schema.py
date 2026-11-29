"""Reading what an app's tool says about its arguments (a JSON schema), so calls fit it."""

from __future__ import annotations

from typing import Any


class Schema:
    """Helpers over a tool's input schema: nested properties, allowed values, required names."""

    BRANCHES = ("anyOf", "oneOf", "allOf")
    MAX_DEPTH = 8

    @staticmethod
    def properties(schema: Any) -> dict[str, Any]:
        """The arguments of an object schema, by name (empty if there are none)."""
        found = schema.get("properties") if isinstance(schema, dict) else None
        return found if isinstance(found, dict) else {}

    @staticmethod
    def required(schema: Any) -> list[str]:
        """The names of the arguments the schema says must be given."""
        found = schema.get("required") if isinstance(schema, dict) else None
        return [name for name in found if isinstance(name, str)] if isinstance(found, list) else []

    @classmethod
    def find(cls, schema: Any, name: str, depth: int = 0) -> dict[str, Any] | None:
        """The first property called ``name`` anywhere in ``schema``, at any depth."""
        if depth > cls.MAX_DEPTH or not isinstance(schema, dict):
            return None
        properties = cls.properties(schema)
        if isinstance(properties.get(name), dict):
            return properties[name]
        children: list[Any] = list(properties.values())
        children.append(schema.get("items"))
        for branch in cls.BRANCHES:
            children += schema.get(branch) or []
        for child in children:
            found = cls.find(child, name, depth + 1)
            if found is not None:
                return found
        return None

    @classmethod
    def options(cls, prop: Any, depth: int = 0) -> list[Any]:
        """The values a property may take (``enum`` or ``const``, also inside any-of branches)."""
        if depth > cls.MAX_DEPTH or not isinstance(prop, dict):
            return []
        values: list[Any] = list(prop.get("enum") or [])
        if "const" in prop:
            values.append(prop["const"])
        for branch in cls.BRANCHES:
            for child in prop.get(branch) or []:
                values += cls.options(child, depth + 1)
        return values

    @classmethod
    def choose(cls, prop: Any, preferred: str, default: str) -> str:
        """The allowed value that is ``preferred`` in any letter case; else the first allowed one.

        Apps spell the same value differently (``text`` or ``Text``): the spelling is read from
        the tool's own description, never assumed. ``default`` is for a tool that lists none.
        """
        options = [value for value in cls.options(prop) if isinstance(value, str)]
        for value in options:
            if value.lower() == preferred.lower():
                return value
        return options[0] if options else default

    @classmethod
    def takes_strings(cls, prop: Any) -> bool:
        """Whether a list property holds plain strings rather than objects."""
        items = prop.get("items") if isinstance(prop, dict) else None
        if not isinstance(items, dict):
            return False
        if items.get("type") == "string":
            return True
        return any(
            isinstance(child, dict) and child.get("type") == "string"
            for branch in cls.BRANCHES
            for child in items.get(branch) or []
        )
