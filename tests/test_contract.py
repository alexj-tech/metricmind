"""API contract tests.

1. The v1 API must not break the saved contract (contracts/openapi_v1.json).
2. The breaking-change checker itself must catch real breaking changes.
3. Schemathesis generates many requests from the OpenAPI spec and checks that
   every response matches the documented schema and that nothing returns 500.
"""

import copy
import json

import pytest
import schemathesis
from hypothesis import HealthCheck, settings

from scripts.contract import CONTRACT_FILE, breaking_changes, v1_contract

from .conftest import make_app


@pytest.fixture(scope="module")
def saved():
    return json.loads(CONTRACT_FILE.read_text())


@pytest.fixture(scope="module")
def current(service):
    return v1_contract(make_app(service).openapi())


def test_v1_has_no_breaking_changes(saved, current):
    assert breaking_changes(saved, current) == []


def test_removed_response_field_is_breaking(saved):
    new = copy.deepcopy(saved)
    del new["components"]["schemas"]["QueryResponseV1"]["properties"]["unit"]
    assert any("field 'unit' was removed" in p for p in breaking_changes(saved, new))


def test_new_required_request_field_is_breaking(saved):
    new = copy.deepcopy(saved)
    new["components"]["schemas"]["QueryRequestV1"]["required"].append("client_id")
    new["components"]["schemas"]["QueryRequestV1"]["properties"]["client_id"] = {"type": "string"}
    assert any("new required request field 'client_id'" in p for p in breaking_changes(saved, new))


def test_type_change_and_removed_endpoint_are_breaking(saved):
    new = copy.deepcopy(saved)
    new["components"]["schemas"]["MetricSummaryV1"]["properties"]["unit"] = {"type": "integer"}
    del new["paths"]["/v1/metrics/{name}"]
    problems = breaking_changes(saved, new)
    assert any("changed type" in p for p in problems)
    assert any("/v1/metrics/{name}: endpoint was removed" in p for p in problems)


def test_new_optional_field_is_not_breaking(saved):
    new = copy.deepcopy(saved)
    new["components"]["schemas"]["QueryRequestV1"]["properties"]["timezone"] = {"type": "string"}
    new["components"]["schemas"]["QueryResponseV1"]["properties"]["source"] = {"type": "string"}
    assert breaking_changes(saved, new) == []


# ---------------------------------------------------------------- schemathesis
@pytest.fixture(scope="module")
def api_schema(service, rsa_keys):
    # Run against the secured app, so the authentication checks are tested too
    return schemathesis.openapi.from_asgi("/openapi.json", make_app(service, "local", rsa_keys[1]))


schema = schemathesis.pytest.from_fixture("api_schema")


@schema.parametrize()
@settings(max_examples=25, deadline=None, suppress_health_check=list(HealthCheck))
def test_api_matches_its_openapi_schema(case, make_token):
    # Checks: no 5xx, response bodies and content types match the spec, every status code is
    # documented, invalid input and missing/bad tokens are rejected.
    # positive_data_acceptance is excluded on purpose: some rules of the semantic layer (for example
    # "rainy_days cannot be split by date") cannot be written in OpenAPI, so a request that matches
    # the schema can still get a documented 400.
    case.call_and_validate(
        headers={"Authorization": f"Bearer {make_token(['Read', 'Admin'])}"},
        excluded_checks=[schemathesis.checks.positive_data_acceptance],
    )
