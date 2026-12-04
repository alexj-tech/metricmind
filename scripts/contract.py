"""API contract tools for the frozen v1 API.

    python -m scripts.contract export   # write contracts/openapi_v1.json from the current app
    python -m scripts.contract check    # fail if the current v1 API breaks the saved contract

A change is BREAKING when an existing client could stop working:
  * an endpoint or method is removed
  * a request field or query parameter is removed, or a new one is required
  * a response field is removed, is no longer always present, or changes type
Adding endpoints, optional request fields or new response fields is allowed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

CONTRACT_FILE = Path(__file__).resolve().parents[1] / "contracts" / "openapi_v1.json"
METHODS = ("get", "post", "put", "patch", "delete")


def v1_contract(spec: dict, prefix: str = "/v1") -> dict:
    """Keep only the v1 paths and the components they need."""
    return {
        "openapi": spec["openapi"],
        "info": {"title": spec["info"]["title"], "contract": prefix},
        "paths": {p: v for p, v in spec["paths"].items() if p.startswith(prefix)},
        "components": spec.get("components", {}),
    }


def _resolve(schema: dict, spec: dict) -> dict:
    while "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        schema = spec["components"]["schemas"][name]
    return schema


def _signature(schema: dict, spec: dict) -> str:
    """A short text that describes a type, so two schemas can be compared."""
    schema = _resolve(schema or {}, spec)
    if "anyOf" in schema:
        return "|".join(sorted(_signature(s, spec) for s in schema["anyOf"]))
    kind = schema.get("type", "any")
    if kind == "array":
        return f"array<{_signature(schema.get('items', {}), spec)}>"
    if kind == "object" and "additionalProperties" in schema:
        return f"map<{_signature(schema['additionalProperties'] or {}, spec)}>"
    return kind + (f":{schema['format']}" if "format" in schema else "")


def _compare_objects(old: dict, new: dict, old_spec, new_spec, where: str, request: bool) -> list[str]:
    problems = []
    old, new = _resolve(old, old_spec), _resolve(new, new_spec)

    # Arrays of objects: compare the item schemas
    if old.get("type") == "array" and new.get("type") == "array":
        return _compare_objects(old["items"], new["items"], old_spec, new_spec, f"{where}[]", request)

    old_props, new_props = old.get("properties", {}), new.get("properties", {})
    old_req, new_req = set(old.get("required", [])), set(new.get("required", []))

    for name, old_prop in old_props.items():
        if name not in new_props:
            problems.append(f"{where}: field '{name}' was removed")
            continue
        if _signature(old_prop, old_spec) != _signature(new_props[name], new_spec):
            problems.append(
                f"{where}: field '{name}' changed type "
                f"{_signature(old_prop, old_spec)} -> {_signature(new_props[name], new_spec)}"
            )
        elif _resolve(old_prop, old_spec).get("properties"):
            problems += _compare_objects(old_prop, new_props[name], old_spec, new_spec, f"{where}.{name}", request)
        if not request and name in old_req and name not in new_req:
            problems.append(f"{where}: response field '{name}' is no longer always present")

    if request:
        for name in new_req - old_req:
            problems.append(f"{where}: new required request field '{name}'")
    elif not old_props and _signature(old, old_spec) != _signature(new, new_spec):
        problems.append(f"{where}: type changed {_signature(old, old_spec)} -> {_signature(new, new_spec)}")
    return problems


def breaking_changes(old_spec: dict, new_spec: dict) -> list[str]:
    problems = []
    for path, old_item in old_spec["paths"].items():
        new_item = new_spec["paths"].get(path)
        if new_item is None:
            problems.append(f"{path}: endpoint was removed")
            continue
        for method in METHODS:
            if method not in old_item:
                continue
            where = f"{method.upper()} {path}"
            if method not in new_item:
                problems.append(f"{where}: method was removed")
                continue
            old_op, new_op = old_item[method], new_item[method]

            # Query and path parameters
            old_params = {p["name"]: p for p in old_op.get("parameters", [])}
            new_params = {p["name"]: p for p in new_op.get("parameters", [])}
            for name in old_params.keys() - new_params.keys():
                problems.append(f"{where}: parameter '{name}' was removed")
            for name, p in new_params.items():
                if p.get("required") and name not in old_params:
                    problems.append(f"{where}: new required parameter '{name}'")

            # Request body
            old_body = old_op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            new_body = new_op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if old_body and new_body:
                problems += _compare_objects(old_body, new_body, old_spec, new_spec, f"{where} request", True)
            elif old_body and not new_body:
                problems.append(f"{where}: request body was removed")

            # Successful response body
            for code in ("200", "201"):
                old_resp = old_op.get("responses", {}).get(code, {}).get("content", {}).get("application/json")
                if not old_resp:
                    continue
                new_resp = new_op.get("responses", {}).get(code, {}).get("content", {}).get("application/json")
                if not new_resp:
                    problems.append(f"{where}: response {code} was removed")
                    continue
                problems += _compare_objects(
                    old_resp["schema"], new_resp["schema"], old_spec, new_spec, f"{where} response {code}", False
                )
    return problems


def main(argv: list[str]) -> int:
    from app.main import create_app

    current = v1_contract(create_app().openapi())
    if argv[:1] == ["export"]:
        CONTRACT_FILE.parent.mkdir(exist_ok=True)
        CONTRACT_FILE.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
        print(f"wrote {CONTRACT_FILE}")
        return 0
    saved = json.loads(CONTRACT_FILE.read_text())
    problems = breaking_changes(saved, current)
    for p in problems:
        print(f"BREAKING  {p}")
    print("v1 contract OK" if not problems else f"{len(problems)} breaking change(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
