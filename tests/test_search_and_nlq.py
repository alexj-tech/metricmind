"""Vector search and natural-language questions."""

import pytest

from app.nlq import QuestionError
from app.search.vectors import HashingEmbedder

from .conftest import LAST_DAY


def test_embeddings_are_normalised_and_deterministic():
    e = HashingEmbedder()
    a, b = e.embed("total rainfall in Galway"), e.embed("total rainfall in Galway")
    assert a == b
    assert len(a) == 256
    assert abs(sum(v * v for v in a) - 1.0) < 1e-9


@pytest.mark.parametrize(
    "text, metric",
    [
        ("how much rain", "total_precipitation"),
        ("number of rainy days", "rainy_days"),
        ("storm gusts", "max_wind_speed"),
        ("frost overnight", "min_temperature"),
        ("how humid", "avg_humidity"),
        ("hottest day", "max_temperature"),
    ],
)
def test_search_finds_the_right_metric(service, text, metric):
    assert service.search.search(text, 1)[0][0] == metric


@pytest.mark.parametrize(
    "question, metric, dims, filters, order, limit",
    [
        ("Which Irish city had the highest average temperature yesterday?", "avg_temperature", ["city"], {}, "desc", 1),
        ("Which county was the windiest last month?", "avg_wind_speed", ["county"], {}, "desc", 1),
        ("How many rainy days in Galway this year?", "rainy_days", [], {"city": ["Galway"]}, None, None),
        (
            "Top 3 wettest cities in Munster last 30 days",
            "total_precipitation",
            ["city"],
            {"province": ["Munster"]},
            "desc",
            3,
        ),
        ("Which province had the lowest minimum temperature in 2025?", "min_temperature", ["province"], {}, "asc", 1),
        ("Monthly rainfall in County Cork", "total_precipitation", ["month"], {"county": ["Cork"]}, None, 100),
        ("Where did it rain the most last week?", "total_precipitation", ["city"], {}, "desc", 1),
    ],
)
def test_questions_are_interpreted(service, question, metric, dims, filters, order, limit):
    interpretation, result, answer = service.ask(question)
    q = interpretation.query
    assert (q.metric, q.dimensions, q.filters) == (metric, dims, filters)
    if order:
        assert q.order_by == "value" and q.descending == (order == "desc")
    if limit:
        assert q.limit == limit
        assert len(result.rows) <= limit
    assert answer


def test_example_question_end_to_end(service):
    interpretation, result, answer = service.ask("Which Irish city had the highest average temperature yesterday?")
    assert interpretation.query.start_date == interpretation.query.end_date == LAST_DAY
    best = result.rows[0]
    assert answer == f"{best['city']} had the highest average temperature: {best['value']} °C (on {LAST_DAY})."


def test_unrelated_question_is_refused(service):
    with pytest.raises(QuestionError):
        service.ask("what is the meaning of life")


def test_ignored_grouping_is_explained(service):
    interpretation, _, _ = service.ask("rainy days by day in Cork")
    assert interpretation.query.dimensions == []
    assert "cannot be split by date" in interpretation.notes[0]
