"""Turn a metric request into a parameterised SQL query.

Safety rules:
  * metric and dimension names must exist in the semantic layer (allow-list)
  * all SQL text comes from the YAML file, never from the request
  * every value from the request (dates, filter values, limit) is a bind parameter
So a request like {"city": ["x' OR 1=1 --"]} is just a city name that matches nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .semantic.layer import SemanticLayer

# Placeholder style for each database driver
PLACEHOLDERS = {"sqlite": "?", "postgres": "%s", "hana": "?"}
MAX_LIMIT = 1000


class QueryError(ValueError):
    """The request asks for something the semantic layer does not allow."""


@dataclass
class MetricQuery:
    metric: str
    dimensions: list[str] = field(default_factory=list)
    filters: dict[str, list[str]] = field(default_factory=dict)
    start_date: date | None = None
    end_date: date | None = None
    order_by: str | None = None  # "value" or one of the dimensions
    descending: bool = False
    limit: int = MAX_LIMIT


@dataclass
class BuiltQuery:
    sql: str
    params: list
    columns: list[str]  # public names, in the same order as the SELECT list


def build_query(layer: SemanticLayer, query: MetricQuery, dialect: str) -> BuiltQuery:
    if dialect not in PLACEHOLDERS:
        raise QueryError(f"unsupported dialect {dialect}")
    ph = PLACEHOLDERS[dialect]

    # 1. Check the request against the semantic layer
    if query.metric not in layer.metrics:
        raise QueryError(f"unknown metric '{query.metric}'")
    metric = layer.metrics[query.metric]

    if len(set(query.dimensions)) != len(query.dimensions):
        raise QueryError("a dimension is listed twice")
    for dim in list(query.dimensions) + list(query.filters):
        if dim not in layer.dimensions:
            raise QueryError(f"unknown dimension '{dim}'")
        if dim not in metric.dimensions:
            raise QueryError(f"metric '{metric.name}' cannot be split by '{dim}'")
    if query.start_date and query.end_date and query.start_date > query.end_date:
        raise QueryError("start_date is after end_date")
    if not 1 <= query.limit <= MAX_LIMIT:
        raise QueryError(f"limit must be between 1 and {MAX_LIMIT}")
    if query.order_by and query.order_by != "value" and query.order_by not in query.dimensions:
        raise QueryError("order_by must be 'value' or one of the requested dimensions")

    model = layer.model
    params: list = []

    # 2. SELECT: dimensions first, then the metric value.
    # Aliases get a prefix because words like DATE or VALUE are reserved in some databases.
    select_parts = [f"{layer.dimensions[d].expression(dialect)} AS dim_{d}" for d in query.dimensions]
    select_parts.append(f"{metric.sql} AS metric_value")

    # 3. FROM + only the joins that are really needed
    needed_joins = {layer.dimensions[d].join for d in list(query.dimensions) + list(query.filters)} - {None}
    from_sql = f"{model.fact.table} {model.fact.alias}"
    for join_name in sorted(needed_joins):
        join = model.joins[join_name]
        from_sql += f" JOIN {join.table} {join.alias} ON {join.condition}"

    # 4. WHERE: dates and filters, all as bind parameters
    where = []
    if query.start_date:
        where.append(f"{model.fact.time_column} >= {ph}")
        params.append(query.start_date)
    if query.end_date:
        where.append(f"{model.fact.time_column} <= {ph}")
        params.append(query.end_date)
    for dim, values in sorted(query.filters.items()):
        if not values:
            raise QueryError(f"filter '{dim}' has no values")
        where.append(f"{layer.dimensions[dim].expression(dialect)} IN ({', '.join([ph] * len(values))})")
        params.extend(str(v) for v in values)

    sql = f"SELECT {', '.join(select_parts)} FROM {from_sql}"
    if where:
        sql += " WHERE " + " AND ".join(where)

    # 5. GROUP BY / ORDER BY / LIMIT
    if query.dimensions:
        sql += " GROUP BY " + ", ".join(layer.dimensions[d].expression(dialect) for d in query.dimensions)

    direction = "DESC" if query.descending else "ASC"
    if query.order_by == "value":
        sql += f" ORDER BY metric_value {direction}"
    elif query.order_by:
        sql += f" ORDER BY dim_{query.order_by} {direction}"
    elif query.dimensions:
        sql += " ORDER BY " + ", ".join(f"dim_{d}" for d in query.dimensions)

    sql += f" LIMIT {ph}"
    params.append(query.limit)

    return BuiltQuery(sql=sql, params=params, columns=list(query.dimensions) + ["value"])
