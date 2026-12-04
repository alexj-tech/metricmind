# MetricMind – headless metrics API on SAP BTP

![CI](https://github.com/alexj-tech/metricmind/actions/workflows/ci.yml/badge.svg)

MetricMind lets applications and AI agents **discover, search and query business metrics**
without knowing the database. Metrics are defined once in a YAML **semantic layer**. The API
turns requests into safe, parameterised SQL, and it understands plain-English questions with
**vector search**. It runs locally on SQLite or PostgreSQL + pgvector, and on **SAP BTP** with
**SAP HANA Cloud** and **XSUAA**.

```text
POST /v2/ask  {"question": "Which Irish city had the highest average temperature yesterday?"}

{
  "answer": "Killarney had the highest average temperature: 9.2 °C (on 2026-12-03).",
  "interpretation": {"metric": "avg_temperature", "dimensions": ["city"], "order": "desc", "limit": 1,
                     "start_date": "2026-12-03", "end_date": "2026-12-03", "match_score": 0.65},
  "data": [{"city": "Killarney", "value": 9.2}],
  "meta": {"row_count": 1, "duration_ms": 0.13, "sql": "SELECT c.city AS dim_city, AVG(...) ... LIMIT ?"}
}
```

```mermaid
flowchart LR
    C[App / AI agent] -->|JWT| API[FastAPI<br/>/v1 stable · /v2 new]
    API --> AUTH[XSUAA scopes<br/>Read · Admin]
    API --> NLQ[Question parser<br/>time · places · ranking]
    NLQ --> VS[Vector search<br/>pgvector / HANA REAL_VECTOR]
    API --> SB[SQL builder]
    YAML[(metrics.yaml<br/>semantic layer)] --> SB & VS
    SB -->|bind parameters only| DB[(SQLite · PostgreSQL · HANA Cloud)]
```

## Features

| Area | What is in the code |
|---|---|
| **Semantic layer** | `app/semantic/metrics.yaml`: 8 metrics, 5 dimensions, joins, SQL per dialect. Validated at start-up (unknown dimensions, multi-statement SQL and bad names are rejected). |
| **Safe SQL generation** | `app/sql_builder.py`: allow-listed names, SQL text only from the YAML, every value a bind parameter, joins only when needed, limits. Injection attempts are tested on SQLite and PostgreSQL. |
| **Versioned REST API** | `/v1` is frozen for existing clients. `/v2` adds paging, sorting, limits, search, natural-language questions and admin endpoints. |
| **Contract testing** | `scripts/contract.py` compares the v1 OpenAPI spec with `contracts/openapi_v1.json` and fails on breaking changes (removed fields, new required fields, type changes). **Schemathesis** generates requests from the spec and checks every response, status code, content type and auth rule. |
| **Vector search** | Every metric is embedded and stored in **pgvector** (PostgreSQL) or the **HANA Cloud vector engine** (`REAL_VECTOR`, `COSINE_SIMILARITY`). |
| **Natural-language questions** | `app/nlq.py`: dates ("yesterday", "last month", "March 2026"), places (city, county, province), grouping ("which county"), ranking ("highest", "top 3"), metric via vector search. The result is a normal query, so no SQL is ever generated from text. |
| **Security** | XSUAA on BTP via SAP's `sap-xssec`; the same scope checks run locally with RS256 test tokens. `Read` can query; only `Admin` sees generated SQL or rebuilds the index. |
| **Operations** | RFC 7807 errors, JSON structured logs with request ids, liveness and readiness checks, Docker, GitHub Actions. |
| **Performance** | Index analysis with `EXPLAIN ANALYZE` and a Locust benchmark with P50/P95/P99. |

## Run it locally

```bash
pip install -r requirements-dev.txt
python -m scripts.seed                 # SQLite file with 40 Irish cities x 3 years
uvicorn app.main:app --reload          # http://localhost:8000/docs
```

Or with PostgreSQL + pgvector: `docker compose up --build`.

```bash
curl -s localhost:8000/v2/search?q=how+much+rain
curl -s -X POST localhost:8000/v1/query -H 'Content-Type: application/json' \
  -d '{"metric": "rainy_days", "dimensions": ["county"], "filters": {"province": ["Connacht"]}}'
curl -s -X POST localhost:8000/v2/ask -H 'Content-Type: application/json' \
  -d '{"question": "Top 3 wettest cities in Munster last 30 days"}'
```

The weather data is **synthetic** (generated with seasons, wetter west, milder coasts, fixed seed),
on top of real city, county and province names and coordinates.

## Deploy on SAP BTP

`manifest.yml`, `mta.yaml` and `xs-security.json` deploy the API to the Cloud Foundry runtime with
an XSUAA instance and a HANA Cloud schema. On BTP the app reads both bindings from `VCAP_SERVICES`
and switches to `AUTH_MODE=xsuaa` and `DB_BACKEND=hana` automatically.
Step-by-step guide for a free trial: **[docs/sap-btp-deployment.md](docs/sap-btp-deployment.md)**.

## Tests

```bash
pytest                                                    # SQLite, auth, contract, schemathesis
DATABASE_URL=postgresql://metricmind:metricmind@localhost:5432/metricmind pytest   # + PostgreSQL/pgvector
python -m scripts.contract check                          # v1 breaking-change gate
```

The PostgreSQL tests check that every query gives **exactly the same result** as on SQLite, which
shows the semantic layer is really database-independent. CI runs lint, the contract gate, all tests
with PostgreSQL + pgvector, a Docker smoke test and a check of the BTP descriptors.

## Performance

**Benchmark** (`python benchmarks/run.py`, full conditions in [RESULTS.md](benchmarks/results/RESULTS.md)):
50 concurrent users, 2 vCPU, PostgreSQL 16, 219,160 rows, JWT checked on every request.

| | Req/s | P50 | P95 | P99 | Failures |
|---|---:|---:|---:|---:|---:|
| All requests (60 s, 20,395 requests) | 340 | 13 ms | 45 ms | 63 ms | 0 |

**Query optimisation** ([details](docs/query-optimisation.md)): an index on `(obs_date, city_id)`
made all-Ireland date-range queries **22× faster** (5.93 ms → 0.27 ms). City-level queries did not
need it, because the composite primary key already serves them.

## Project layout

```text
app/
  semantic/metrics.yaml   the semantic layer          semantic/layer.py   loading + validation
  sql_builder.py          safe SQL generation          service.py          queries and questions
  nlq.py                  question parsing             search/vectors.py   embeddings + vector stores
  auth.py                 XSUAA / local JWT            api/                v1 and v2 routes, models
  db/databases.py         SQLite, PostgreSQL, HANA     main.py             app, logging, errors
scripts/  seed.py · contract.py · explain.py
contracts/openapi_v1.json   frozen v1 contract
benchmarks/                  Locust load test and results
docs/                        BTP deployment, query optimisation
manifest.yml · mta.yaml · xs-security.json   SAP BTP descriptors
```

## Honest limits

- **Embeddings**: the default embedder uses feature hashing (words and word pieces), not a neural model.
  It needs no download and works well for a small catalogue with written synonyms. A model-based embedder
  (for example SAP AI Core or a sentence-transformer) can be plugged in through the same `embed()` method.
- **Question parsing** is rule-based. It covers common phrasings, and it explains in `notes` when it ignores
  part of a question, but it is not a full language model.
- **SAP HANA Cloud and XSUAA** code paths are written against SAP's official libraries (`hdbcli`, `sap-xssec`)
  but are not run in CI, because that needs a BTP account. SQLite and PostgreSQL paths are fully tested.
- Kubernetes / SAP BTP Kyma deployment is not included.
