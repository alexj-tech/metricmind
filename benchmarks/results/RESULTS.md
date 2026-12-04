# Benchmark results

Run on 2026-12-04 with `python benchmarks/run.py --users 50 --duration 60 --workers 2`.

**Test conditions**

- Machine: 2 vCPU, Linux x86_64, Python 3.13.18
- API: uvicorn with 2 workers, PostgreSQL 16 + pgvector on the same machine
- Data: 40 cities, 219,160 daily rows (15 years, `python -m scripts.seed --years 15`)
- Every request carries a JWT that is verified (RS256) and checked for the Read scope
- Load: 50 concurrent Locust users, 0.05–0.2 s think time, 60 s, load generator on the same machine

| Endpoint | Requests | Failures | Req/s | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `GET /v2/search` | 3339 | 0 | 55.6 | 12 | 42 | 60 | 108 |
| `POST /v1/query` | 6893 | 0 | 114.9 | 13 | 45 | 62 | 114 |
| `POST /v2/ask` | 1744 | 0 | 29.1 | 15 | 49 | 67 | 114 |
| `POST /v2/query` | 8419 | 0 | 140.3 | 13 | 45 | 62 | 111 |
| **All requests** | 20395 | 0 | 339.9 | 13 | 45 | 63 | 114 |

Locust rounds percentiles, so small values are shown to the nearest few milliseconds.
