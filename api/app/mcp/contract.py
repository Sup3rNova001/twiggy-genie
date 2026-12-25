"""Describe and diff the public MCP contract of the eight required tools.

Pure functions with no app imports: tests/test_contract.py (in-process) and scripts/contract_probe.py (against
a deployed server) both use them, so the snapshot means the same thing in both places.
"""

from typing import Any

MAX_DEPTH = 6


def _resolve(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        node = defs[node["$ref"].rsplit("/", 1)[-1]]
    return node


def _label(node: dict[str, Any], defs: dict[str, Any]) -> str:
    node = _resolve(node, defs)
    if "anyOf" in node:
        return "|".join(sorted({_label(n, defs) for n in node["anyOf"]}))
    if "enum" in node:
        return "enum:" + ",".join(map(str, node["enum"]))
    kind = node.get("type") or ("object" if "properties" in node else "any")
    if kind == "array":
        return f"array<{_label(node.get('items', {}), defs)}>"
    return kind


def _bounds(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    resolved = _resolve(node, defs)
    found: dict[str, Any] = {}
    for part in [resolved, *resolved.get("anyOf", [])]:
        for key in ("minimum", "maximum"):
            if key in part:
                found[key] = part[key]
    return found


def input_contract(schema: dict[str, Any]) -> dict[str, Any]:
    """Argument names with type, default and bounds, plus the required list: any change here is breaking."""
    defs = schema.get("$defs", {})
    properties = {}
    for name, node in schema.get("properties", {}).items():
        entry: dict[str, Any] = {"type": _label(node, defs), **_bounds(node, defs)}
        if "default" in node:
            entry["default"] = node["default"]
        properties[name] = entry
    return {"required": sorted(schema.get("required", [])), "properties": properties}


def output_paths(schema: dict[str, Any]) -> dict[str, str]:
    """Flatten an output schema to {'items[].dish_id': 'string'}, following nullable and array levels."""
    defs = schema.get("$defs", {})
    out: dict[str, str] = {}

    def walk(node: dict[str, Any], prefix: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        for name, child in _resolve(node, defs).get("properties", {}).items():
            out[f"{prefix}{name}"] = _label(child, defs)
            for branch in _resolve(child, defs).get("anyOf", [child]):
                branch = _resolve(branch, defs)
                if branch.get("type") == "array":
                    walk(branch.get("items", {}), f"{prefix}{name}[].", depth + 1)
                else:
                    walk(branch, f"{prefix}{name}.", depth + 1)

    walk(schema, "", 0)
    return out


def describe_tool(tool: Any) -> dict[str, Any]:
    """Snapshot form of an `mcp.types.Tool`."""
    hints = tool.annotations
    return {
        "annotations": (
            {"destructiveHint": hints.destructiveHint, "readOnlyHint": hints.readOnlyHint} if hints else {}
        ),
        "input": input_contract(tool.inputSchema),
        "output": output_paths(tool.outputSchema or {}),
    }


def diff_contract(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Breaking differences only: inputs and annotations must match exactly; outputs may gain fields."""
    problems: list[str] = []
    for name, want in expected.items():
        got = actual.get(name)
        if got is None:
            problems.append(f"{name}: tool is missing")
            continue
        if got["annotations"] != want["annotations"]:
            problems.append(f"{name}: annotations {got['annotations']} != {want['annotations']}")
        if got["input"] != want["input"]:
            problems.append(f"{name}: input schema changed: {got['input']} != {want['input']}")
        for path, kind in want["output"].items():
            if got["output"].get(path) != kind:
                problems.append(f"{name}: output field {path} is {got['output'].get(path)!r}, not {kind!r}")
    return problems
