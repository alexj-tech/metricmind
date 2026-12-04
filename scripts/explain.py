"""Show how PostgreSQL runs a typical metric query, with and without the date index.

    DB_BACKEND=postgres DATABASE_URL=... python -m scripts.explain

It runs EXPLAIN (ANALYZE, BUFFERS) several times for each case and prints the
plan and the median execution time. The results are in docs/query-optimisation.md.
"""

from __future__ import annotations

import re
import statistics
from datetime import timedelta

from app.config import get_settings
from app.db.databases import PostgresDatabase
from app.semantic.layer import load_semantic_layer
from app.sql_builder import MetricQuery, build_query

RUNS = 15


def explain(db: PostgresDatabase, sql: str, params: list) -> tuple[str, float]:
    times, plan = [], ""
    for _ in range(RUNS):
        rows = db.fetch("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)
        plan = "\n".join(r[0] for r in rows)
        times.append(float(re.search(r"Execution Time: ([\d.]+) ms", plan).group(1)))
    return plan, statistics.median(times)


def compare(db, layer, title: str, query: MetricQuery) -> None:
    built = build_query(layer, query, "postgres")
    print(f"=== {title}\n{built.sql}\nparams: {built.params}\n")

    db.execute("DROP INDEX IF EXISTS idx_weather_date")
    db.execute("ANALYZE fact_weather_daily")
    plan, before = explain(db, built.sql, built.params)
    print(f"--- WITHOUT idx_weather_date (median of {RUNS}: {before:.2f} ms)\n{plan}\n")

    db.execute("CREATE INDEX idx_weather_date ON fact_weather_daily (obs_date, city_id)")
    db.execute("ANALYZE fact_weather_daily")
    plan, after = explain(db, built.sql, built.params)
    print(f"--- WITH idx_weather_date (median of {RUNS}: {after:.2f} ms)\n{plan}\n")
    print(f"speed-up: {before / after:.1f}x\n")


def main() -> None:
    settings = get_settings()
    db = PostgresDatabase(settings.database_url)
    layer = load_semantic_layer(settings.semantic_layer_path)
    db.execute("ANALYZE dim_city")

    last_day = db.fetch("SELECT max(obs_date) FROM fact_weather_daily")[0][0]
    total = db.fetch("SELECT count(*) FROM fact_weather_daily")[0][0]
    month_ago = last_day - timedelta(29)
    print(f"rows in fact_weather_daily: {total}\n")

    # 1. Grouped by city: the join drives the query, so the primary key (city_id, obs_date) can be used
    compare(
        db,
        layer,
        "Q1: highest average temperature by city, last 30 days",
        MetricQuery(
            "avg_temperature",
            ["city"],
            start_date=month_ago,
            end_date=last_day,
            order_by="value",
            descending=True,
            limit=1,
        ),
    )
    # 2. No city dimension: there is no join, so only an index that STARTS with obs_date helps
    compare(
        db,
        layer,
        "Q2: total precipitation by day, all of Ireland, last 30 days",
        MetricQuery("total_precipitation", ["date"], start_date=month_ago, end_date=last_day),
    )
    db.close()


if __name__ == "__main__":
    main()
