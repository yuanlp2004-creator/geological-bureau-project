"""Generate the core API response types from FastAPI's OpenAPI document.

Run from app with python tools/generate_api_contract.py --write after changing
a response. The frontend build checks both generated files against OpenAPI.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
GENERATED = APP / "frontend" / "src" / "api"
SCHEMA_FILE = GENERATED / "coreResponses.schema.json"
TYPES_FILE = GENERATED / "coreResponses.generated.ts"
COMPONENT_PREFIX = "#/components/schemas/"
CONTRACT_MARKER = "x-geospectrum-contract"
ANNOTATIONS = {"title", "description", "default", "examples", CONTRACT_MARKER}


def read_contract(openapi: dict) -> dict:
    components = openapi["components"]["schemas"]
    schemas = {}

    def is_contract(schema: dict) -> bool:
        if "$ref" in schema:
            return components[schema["$ref"].removeprefix(COMPONENT_PREFIX)].get(CONTRACT_MARKER) is True
        if "items" in schema:
            return is_contract(schema["items"])
        for key in ("anyOf", "oneOf"):
            if key in schema:
                return any(is_contract(item) for item in schema[key])
        return False

    def clean(schema: dict) -> dict:
        result = {key: value for key, value in schema.items() if key not in ANNOTATIONS}
        # Some Pydantic versions spell out the JSON Schema default for open maps.
        if "properties" not in result and result.get("additionalProperties") is True:
            del result["additionalProperties"]
        # Older Pydantic includes both keywords for a single Literal.
        if "const" in result:
            result.setdefault("enum", [result["const"]])
        if "$ref" in result:
            name = result["$ref"].removeprefix(COMPONENT_PREFIX)
            if name not in schemas:
                schemas[name] = None
                schemas[name] = clean(components[name])
        if "properties" in result:
            result["properties"] = {key: clean(value) for key, value in result["properties"].items()}
        if "required" in result:
            result["required"] = sorted(result["required"])
        for key in ("anyOf", "oneOf", "prefixItems"):
            if key in result:
                result[key] = [clean(item) for item in result[key]]
        for key in ("items", "additionalProperties"):
            if isinstance(result.get(key), dict):
                result[key] = clean(result[key])
        return result

    responses = {}
    for path, operations in openapi["paths"].items():
        for method, operation in operations.items():
            for status, response in operation.get("responses", {}).items():
                schema = response.get("content", {}).get("application/json", {}).get("schema", {})
                if status.startswith("2") and is_contract(schema):
                    responses[f"{method.upper()} {path}"] = {"status": status, "schema": clean(schema)}
    return {"responses": responses, "schemas": schemas}


def typescript(schema: dict) -> str:
    if "$ref" in schema:
        return schema["$ref"].removeprefix(COMPONENT_PREFIX)
    if "const" in schema:
        return json.dumps(schema["const"])
    variants = schema.get("enum")
    if variants is not None:
        return " | ".join(json.dumps(value) for value in variants)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return " | ".join(typescript(item) for item in schema[key])
    kind = schema.get("type")
    if kind == "array":
        if "prefixItems" in schema:
            return "[" + ", ".join(typescript(item) for item in schema["prefixItems"]) + "]"
        return f"Array<{typescript(schema['items'])}>"
    if kind == "object":
        required = set(schema.get("required", ()))
        properties = [
            f"  {json.dumps(name)}{'' if name in required else '?'}: {typescript(value)}"
            for name, value in sorted(schema.get("properties", {}).items())
        ]
        extras = schema.get("additionalProperties", {})
        if not properties:
            return f"Record<string, {typescript(extras if isinstance(extras, dict) else {})}>"
        if extras is not False:
            properties.append("  [key: string]: unknown")
        return "{\n" + "\n".join(properties) + "\n}"
    if kind in ("integer", "number"):
        return "number"
    if kind in ("boolean", "string", "null"):
        return kind
    if not schema:
        return "unknown"
    raise ValueError(f"Unsupported response schema for TypeScript generation: {schema}")


def render_types(contract: dict) -> str:
    definitions = [
        "// Generated from FastAPI OpenAPI by app/tools/generate_api_contract.py.",
        "",
    ]
    for name, schema in sorted(contract["schemas"].items()):
        if not name.isidentifier():
            raise ValueError(f"Response component {name!r} needs a distinct TypeScript-compatible model name")
        definitions.extend([f"export type {name} = {typescript(schema)}", ""])
    definitions.append("export type CoreResponses = {")
    for route, response in sorted(contract["responses"].items()):
        definitions.append(f"  {json.dumps(route)}: {typescript(response['schema'])}")
    definitions.extend(["}", "", "export type CoreResponse<Route extends keyof CoreResponses> = CoreResponses[Route]", ""])
    return "\n".join(definitions)


def render_schema(contract: dict) -> str:
    # One line per operation or component lets review show which public shapes changed.
    sections = []
    for key, entries in contract.items():
        lines = [
            f"    {json.dumps(name)}: {json.dumps(schema, sort_keys=True, separators=(',', ':'))}"
            for name, schema in sorted(entries.items())
        ]
        sections.append(f"  {json.dumps(key)}: {{\n" + ",\n".join(lines) + "\n  }")
    return "{\n" + ",\n".join(sections) + "\n}\n"


def breaking_changes(previous: dict, current: dict) -> list[str]:
    issues = []

    def dereference(schema, contract):
        if "$ref" in schema:
            return contract["schemas"][schema["$ref"].removeprefix(COMPONENT_PREFIX)]
        return schema

    def compare(old, new, location, parents=frozenset()):
        refs = (old.get("$ref"), new.get("$ref"))
        if all(refs) and refs in parents:
            return
        old = dereference(old, previous)
        new = dereference(new, current)
        descendants = parents | {refs} if all(refs) else parents
        old_properties = old.get("properties", {})
        new_properties = new.get("properties", {})
        old_required = set(old.get("required", ()))
        new_required = set(new.get("required", ()))
        for key in sorted(old_properties.keys() - new_properties.keys()):
            issues.append(f"{location}.{key}: response field was removed")
        for key in sorted(old_required ^ new_required):
            issues.append(f"{location}.{key}: response field requiredness changed")
        for key in sorted(old_properties.keys() & new_properties.keys()):
            compare(old_properties[key], new_properties[key], f"{location}.{key}", descendants)
        for key in ("items", "additionalProperties"):
            if isinstance(old.get(key), dict) and isinstance(new.get(key), dict):
                compare(old[key], new[key], f"{location}.{key}", descendants)
        for key in ("anyOf", "oneOf", "prefixItems"):
            if len(old.get(key, ())) == len(new.get(key, ())):
                for index, (left, right) in enumerate(zip(old.get(key, ()), new.get(key, ()))):
                    compare(left, right, f"{location}.{key}[{index}]", descendants)
        structural = {"properties", "required", "items", "additionalProperties", "anyOf", "oneOf", "prefixItems"}
        old_facets = {key: value for key, value in old.items() if key not in structural}
        new_facets = {key: value for key, value in new.items() if key not in structural}
        for key in ("items", "additionalProperties"):
            if not (isinstance(old.get(key), dict) and isinstance(new.get(key), dict)):
                old_facets[key] = old.get(key)
                new_facets[key] = new.get(key)
        for key in ("anyOf", "oneOf", "prefixItems"):
            old_facets[key] = len(old.get(key, ()))
            new_facets[key] = len(new.get(key, ()))
        if old_facets != new_facets:
            issues.append(f"{location}: response value schema changed")

    for route, old in sorted(previous["responses"].items()):
        new = current["responses"].get(route)
        if new is None:
            issues.append(f"{route}: core response was removed")
        elif old["status"] != new["status"]:
            issues.append(f"{route}: success status changed from {old['status']} to {new['status']}")
        else:
            compare(old["schema"], new["schema"], route)
    return list(dict.fromkeys(issues))


def committed_contract() -> dict | None:
    try:
        result = subprocess.run(
            ["git", "show", "HEAD:./" + SCHEMA_FILE.relative_to(APP).as_posix()],
            cwd=APP, capture_output=True, check=False,
        )
    except FileNotFoundError:
        return None
    return json.loads(result.stdout) if result.returncode == 0 else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Update generated files after a compatible change")
    parser.add_argument("--check", action="store_true", help="Check generated files without writing")
    args = parser.parse_args()

    sys.path.insert(0, str(APP))
    from backend.main import app

    current = read_contract(app.openapi())
    baselines = [committed_contract()]
    if SCHEMA_FILE.exists():
        baselines.append(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
    issues = list(dict.fromkeys(
        issue for previous in baselines if previous is not None for issue in breaking_changes(previous, current)
    ))
    if issues:
        print("Breaking core API response changes:\n" + "\n".join(issues), file=sys.stderr)
        return 1
    outputs = {SCHEMA_FILE: render_schema(current), TYPES_FILE: render_types(current)}
    if args.write:
        for file, output in outputs.items():
            file.write_text(output, encoding="utf-8", newline="\n")
    else:
        stale = [file.name for file, output in outputs.items()
                 if not file.exists() or file.read_text(encoding="utf-8") != output]
        if stale:
            print(f"Core API response drift in {', '.join(stale)}. Run python tools/generate_api_contract.py --write from app.",
                  file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
