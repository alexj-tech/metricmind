"""The core of the API, without any HTTP: run metric queries and answer questions.

The FastAPI routes in app/api/ are thin wrappers around this class, which
makes it easy to test and to reuse (for example from a script or an agent tool).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .nlq import Interpretation, answer_text, interpret
from .search.vectors import MetricSearch, create_vector_store
from .semantic.layer import SemanticLayer
from .sql_builder import BuiltQuery, MetricQuery, build_query


@dataclass
class QueryResult:
    rows: list[dict]
    built: BuiltQuery
    duration_ms: float


class MetricService:
    def __init__(self, layer: SemanticLayer, db, today_fn, search: MetricSearch | None = None):
        self.layer = layer
        self.db = db
        self.today = today_fn
        self.search = search or MetricSearch(layer, create_vector_store(db))
        self._known_values: dict[str, list[str]] | None = None

    def start(self) -> None:
        """Build the vector index. Called once when the app starts."""
        self.search.reindex()

    def known_values(self) -> dict[str, list[str]]:
        """Distinct city / county / province names, used to find places in questions."""
        if self._known_values is None:
            values = {}
            for dim in ("city", "county", "province"):
                rows = self.db.fetch(f"SELECT DISTINCT {dim} FROM dim_city")  # column names from code, not input
                values[dim] = sorted(r[0] for r in rows)
            self._known_values = values
        return self._known_values

    def run(self, query: MetricQuery) -> QueryResult:
        built = build_query(self.layer, query, self.db.dialect)  # raises QueryError for anything not allowed
        metric = self.layer.metric(query.metric)
        started = time.perf_counter()
        raw_rows = self.db.fetch(built.sql, built.params)
        duration_ms = (time.perf_counter() - started) * 1000

        rows = []
        for raw in raw_rows:
            row = {}
            for column, value in zip(built.columns, raw, strict=True):
                if column == "value":
                    value = None if value is None else round(float(value), metric.decimals)
                    if value is not None and metric.decimals == 0:
                        value = int(value)
                elif hasattr(value, "isoformat"):
                    value = value.isoformat()
                row[column] = value
            rows.append(row)
        return QueryResult(rows=rows, built=built, duration_ms=round(duration_ms, 2))

    def ask(self, question: str) -> tuple[Interpretation, QueryResult, str]:
        interpretation = interpret(question, self.search, self.known_values(), self.layer, self.today())
        result = self.run(interpretation.query)
        metric = self.layer.metric(interpretation.query.metric)
        return interpretation, result, answer_text(interpretation, metric.label, metric.unit, result.rows)
