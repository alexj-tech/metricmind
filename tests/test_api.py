"""HTTP behaviour of v1 and v2, errors and health checks."""


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/health/ready").json() == {"status": "ready"}


def test_v1_list_and_detail(client):
    metrics = client.get("/v1/metrics").json()
    assert {"name", "label", "description", "unit"} == set(metrics[0])
    detail = client.get("/v1/metrics/total_precipitation").json()
    assert "month" in detail["dimensions"]


def test_v1_query(client):
    r = client.post(
        "/v1/query",
        json={
            "metric": "avg_temperature",
            "dimensions": ["province"],
            "start_date": "2026-11-01",
            "end_date": "2026-11-30",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["columns"] == ["province", "value"]
    assert len(body["rows"]) == 4


def test_v2_query_sorting_limit_and_sql_for_admin(client):
    r = client.post(
        "/v2/query",
        json={
            "metric": "total_precipitation",
            "dimensions": ["city"],
            "order_by": "value",
            "order": "desc",
            "limit": 5,
        },
    )
    body = r.json()
    values = [row["value"] for row in body["data"]]
    assert values == sorted(values, reverse=True) and len(values) == 5
    assert body["meta"]["row_count"] == 5
    assert body["meta"]["sql"].startswith("SELECT")  # auth off = all scopes


def test_v2_metrics_paging(client):
    page = client.get("/v2/metrics", params={"limit": 3, "offset": 6}).json()
    assert page["total"] == 8 and len(page["items"]) == 2
    assert page["items"][0]["dimensions"][0]["label"]


def test_v2_search_and_ask(client):
    hits = client.get("/v2/search", params={"q": "how much rain", "k": 2}).json()["results"]
    assert hits[0]["name"] == "total_precipitation"
    r = client.post("/v2/ask", json={"question": "Which Irish city had the highest average temperature yesterday?"})
    assert r.status_code == 200
    assert r.json()["interpretation"]["dimensions"] == ["city"]


def test_errors_use_problem_details(client):
    r = client.post("/v1/query", json={"metric": "drop_table"})
    assert r.status_code == 400
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json()["title"] == "Invalid query"

    r = client.post("/v1/query", json={"metric": "avg_temperature", "sql": "SELECT 1"})
    assert r.status_code == 422  # unknown fields are refused

    assert client.get("/v1/metrics/nope").status_code == 404
    assert client.post("/v2/ask", json={"question": "what is the meaning of life"}).status_code == 422


def test_request_id_is_returned(client):
    r = client.get("/health", headers={"x-request-id": "abc123"})
    assert r.headers["x-request-id"] == "abc123"


def test_unknown_query_parameter_is_rejected(client):
    r = client.get("/v2/metrics", params={"limt": 5})
    assert r.status_code == 422
    assert "limt" in r.json()["detail"]
