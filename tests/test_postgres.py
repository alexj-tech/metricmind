"""PostgreSQL + pgvector backend. Skipped unless DATABASE_URL is set.

The same queries must give the same answers on PostgreSQL as on SQLite:
the semantic layer and the SQL builder are shared, only the dialect differs.
"""

import os
from datetime import date

import pytest

from app.db.databases import PostgresDatabase
from app.search.vectors import PgVectorStore
from app.service import MetricService
from app.sql_builder import MetricQuery
from scripts.seed import seed

from .conftest import LAST_DAY, TODAY

DATABASE_URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL not set")


@pytest.fixture(scope="module")
def pg_service(layer):
    db = PostgresDatabase(DATABASE_URL)
    seed(db, years=2, end=LAST_DAY)
    svc = MetricService(layer, db, lambda: TODAY)
    svc.start()
    yield svc
    db.close()


def test_uses_pgvector(pg_service):
    assert isinstance(pg_service.search.store, PgVectorStore)
    assert pg_service.db.fetch("SELECT count(*) FROM metric_embeddings")[0][0] == 8
    assert pg_service.search.search("how much rain", 1)[0][0] == "total_precipitation"


@pytest.mark.parametrize(
    "query",
    [
        MetricQuery("avg_temperature", ["province"], start_date=date(2026, 1, 1), end_date=date(2026, 6, 30)),
        MetricQuery("rainy_days", ["county"], {"province": ["Connacht"]}),
        MetricQuery("total_precipitation", ["month"], {"city": ["Galway"]}, start_date=date(2026, 1, 1)),
        MetricQuery("max_wind_speed", ["city"], order_by="value", descending=True, limit=3),
        MetricQuery("avg_humidity"),
    ],
)
def test_same_results_as_sqlite(pg_service, service, query):
    assert pg_service.run(query).rows == service.run(query).rows


def test_question_on_postgres(pg_service, service):
    question = "Which Irish city had the highest average temperature yesterday?"
    assert pg_service.ask(question)[2] == service.ask(question)[2]


def test_injection_attempt_is_harmless(pg_service):
    rows = pg_service.run(MetricQuery("avg_temperature", filters={"city": ["x'); DROP TABLE dim_city; --"]})).rows
    assert rows == [{"value": None}]
    assert pg_service.db.fetch("SELECT count(*) FROM dim_city")[0][0] == 40
