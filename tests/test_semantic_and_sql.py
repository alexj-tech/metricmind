"""Semantic layer validation and safe SQL generation for all three dialects."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.semantic.layer import SemanticLayer
from app.sql_builder import MetricQuery, QueryError, build_query


def test_layer_loads_all_metrics(layer):
    assert len(layer.metrics) == 8
    assert layer.metric("avg_temperature").unit == "°C"


def test_layer_rejects_unknown_dimension(layer):
    data = layer.model_dump()
    data["metrics"]["avg_temperature"]["dimensions"].append("planet")
    with pytest.raises(ValidationError, match="unknown dimensions"):
        SemanticLayer.model_validate(data)


def test_layer_rejects_sql_statements(layer):
    data = layer.model_dump()
    data["metrics"]["avg_temperature"]["sql"] = "AVG(w.temp_mean_c); DROP TABLE dim_city"
    with pytest.raises(ValidationError, match="single expression"):
        SemanticLayer.model_validate(data)


def test_sql_for_grouped_query(layer):
    q = MetricQuery(
        "avg_temperature",
        ["city"],
        {"province": ["Munster"]},
        date(2026, 1, 1),
        date(2026, 1, 31),
        order_by="value",
        descending=True,
        limit=5,
    )
    built = build_query(layer, q, "postgres")
    assert built.sql == (
        "SELECT c.city AS dim_city, AVG(w.temp_mean_c) AS metric_value "
        "FROM fact_weather_daily w JOIN dim_city c ON w.city_id = c.city_id "
        "WHERE w.obs_date >= %s AND w.obs_date <= %s AND c.province IN (%s) "
        "GROUP BY c.city ORDER BY metric_value DESC LIMIT %s"
    )
    assert built.params == [date(2026, 1, 1), date(2026, 1, 31), "Munster", 5]
    assert built.columns == ["city", "value"]


def test_join_only_when_needed(layer):
    built = build_query(layer, MetricQuery("total_precipitation", ["month"]), "sqlite")
    assert "JOIN" not in built.sql
    assert "strftime('%Y-%m', w.obs_date)" in built.sql


@pytest.mark.parametrize(
    "dialect, expected",
    [
        ("sqlite", "strftime('%Y-%m', w.obs_date)"),
        ("postgres", "to_char(w.obs_date, 'YYYY-MM')"),
        ("hana", "TO_VARCHAR(w.obs_date, 'YYYY-MM')"),
    ],
)
def test_dialect_specific_dimension(layer, dialect, expected):
    built = build_query(layer, MetricQuery("avg_temperature", ["month"]), dialect)
    assert expected in built.sql
    placeholder = "%s" if dialect == "postgres" else "?"
    assert built.sql.endswith(f"LIMIT {placeholder}")


def test_filter_values_are_never_put_into_sql(layer):
    evil = "x') OR 1=1; DROP TABLE dim_city; --"
    built = build_query(layer, MetricQuery("avg_temperature", filters={"city": [evil]}), "sqlite")
    assert evil not in built.sql
    assert evil in built.params


@pytest.mark.parametrize(
    "query, message",
    [
        (MetricQuery("drop_table"), "unknown metric"),
        (MetricQuery("avg_temperature", ["planet"]), "unknown dimension"),
        (MetricQuery("rainy_days", ["date"]), "cannot be split by"),
        (MetricQuery("avg_temperature", ["city", "city"]), "listed twice"),
        (MetricQuery("avg_temperature", start_date=date(2026, 2, 1), end_date=date(2026, 1, 1)), "after end_date"),
        (MetricQuery("avg_temperature", limit=5000), "limit must be"),
        (MetricQuery("avg_temperature", ["city"], order_by="county"), "order_by"),
        (MetricQuery("avg_temperature", filters={"city": []}), "no values"),
    ],
)
def test_invalid_queries_are_rejected(layer, query, message):
    with pytest.raises(QueryError, match=message):
        build_query(layer, query, "sqlite")


def test_query_runs_on_sqlite(service):
    result = service.run(MetricQuery("rainy_days", ["province"], start_date=date(2026, 1, 1)))
    assert [r["province"] for r in result.rows] == ["Connacht", "Leinster", "Munster", "Ulster"]
    assert all(isinstance(r["value"], int) for r in result.rows)
