"""Role-based access with XSUAA-style scopes (AUTH_MODE=local uses the same checks as on BTP)."""

from cryptography.hazmat.primitives.asymmetric import rsa

from app.auth import _local_scopes

QUERY = {"metric": "avg_temperature", "dimensions": ["province"]}


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_no_token_is_401(secure_client):
    r = secure_client.get("/v1/metrics")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_health_is_public(secure_client):
    assert secure_client.get("/health").status_code == 200


def test_read_scope_can_query_but_not_see_sql(secure_client, make_token):
    token = make_token(["Read"])
    assert secure_client.get("/v1/metrics", headers=auth(token)).status_code == 200
    r = secure_client.post("/v2/query", json=QUERY, headers=auth(token))
    assert r.status_code == 200
    assert r.json()["meta"]["sql"] is None


def test_admin_scope_sees_sql_and_can_reindex(secure_client, make_token):
    token = make_token(["Read", "Admin"])
    assert secure_client.post("/v2/query", json=QUERY, headers=auth(token)).json()["meta"]["sql"]
    assert secure_client.post("/v2/admin/reindex", headers=auth(token)).json() == {"indexed": 8}


def test_reindex_needs_admin(secure_client, make_token):
    r = secure_client.post("/v2/admin/reindex", headers=auth(make_token(["Read"])))
    assert r.status_code == 403


def test_token_without_scopes_is_403(secure_client, make_token):
    assert secure_client.get("/v1/metrics", headers=auth(make_token([]))).status_code == 403


def test_bad_tokens_are_401(secure_client, make_token):
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for token in [
        make_token(expires_in=-10),  # expired
        make_token(issuer="someone-else"),
        make_token(audience="another-app"),
        make_token(key=other_key),  # wrong signature
        "not-a-jwt",
    ]:
        assert secure_client.get("/v1/metrics", headers=auth(token)).status_code == 401


def test_scopes_of_other_apps_are_ignored():
    assert _local_scopes(["metricmind.Read", "otherapp.Admin", "openid"], "metricmind") == {"Read"}
