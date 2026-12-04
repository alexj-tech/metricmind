"""Natural-language questions -> metric queries.

Example: "Which Irish city had the highest average temperature yesterday?"

    time      "yesterday"            -> start_date = end_date = today - 1
    grouping  "which city"           -> dimensions = [city]
    direction "highest"              -> order by value DESC, limit 1
    metric    vector search on what is left ("average temperature") -> avg_temperature

The parsing is rule-based on purpose: every step is easy to test and explain,
and the result is always a normal MetricQuery that goes through the same
safe SQL builder as every other request. No SQL is ever generated from text.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .sql_builder import MetricQuery

GROUP_WORDS = {
    "city": "city",
    "cities": "city",
    "town": "city",
    "towns": "city",
    "place": "city",
    "places": "city",
    "county": "county",
    "counties": "county",
    "province": "province",
    "provinces": "province",
    "month": "month",
    "months": "month",
    "day": "date",
    "days": "date",
    "date": "date",
    "dates": "date",
}
DESC_WORDS = {
    "highest",
    "most",
    "max",
    "maximum",
    "top",
    "warmest",
    "hottest",
    "wettest",
    "windiest",
    "biggest",
    "largest",
    "greatest",
    "strongest",
    "rainiest",
    "humid",
}
ASC_WORDS = {"lowest", "least", "min", "minimum", "coldest", "driest", "calmest", "smallest", "bottom", "fewest"}
# Words that only say "sort this way" and do not help to find the metric
PURE_DIRECTION = {
    "highest",
    "lowest",
    "most",
    "least",
    "top",
    "bottom",
    "biggest",
    "smallest",
    "largest",
    "greatest",
    "fewest",
}
MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
MIN_SCORE = 0.12  # below this the question probably is not about any metric


class QuestionError(ValueError):
    """We could not understand the question."""


@dataclass
class Interpretation:
    query: MetricQuery
    score: float
    period: str = "all available data"
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
def _parse_time(text: str, today: date) -> tuple[date | None, date | None, str, str]:
    """Find a time expression. Return (start, end, description, text without the expression)."""
    rules = [
        (r"\byesterday\b", lambda m: (today - timedelta(1), today - timedelta(1))),
        (r"\btoday\b", lambda m: (today, today)),
        (
            r"\b(?:last|past|previous)\s+(\d+|" + "|".join(NUMBER_WORDS) + r")\s+days?\b",
            lambda m: (today - timedelta(_num(m.group(1))), today - timedelta(1)),
        ),
        (r"\b(?:last|past|previous)\s+week\b", lambda m: (today - timedelta(7), today - timedelta(1))),
        (r"\bthis\s+week\b", lambda m: (today - timedelta(today.weekday()), today)),
        (r"\b(?:last|previous)\s+month\b", lambda m: _previous_month(today)),
        (r"\bthis\s+month\b", lambda m: (today.replace(day=1), today)),
        (r"\b(?:last|previous)\s+year\b", lambda m: (date(today.year - 1, 1, 1), date(today.year - 1, 12, 31))),
        (r"\bthis\s+year\b", lambda m: (date(today.year, 1, 1), today)),
        (
            r"\b(\d{4}-\d{2}-\d{2})\s+(?:to|and|until)\s+(\d{4}-\d{2}-\d{2})\b",
            lambda m: (date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))),
        ),
        (r"\b(\d{4}-\d{2}-\d{2})\b", lambda m: (date.fromisoformat(m.group(1)),) * 2),
        (r"\b(" + "|".join(MONTHS) + r")\s+(\d{4})\b", lambda m: _month_range(int(m.group(2)), MONTHS[m.group(1)])),
        (r"\b(?:in|during)\s+(" + "|".join(MONTHS) + r")\b", lambda m: _last_month_named(MONTHS[m.group(1)], today)),
        (
            r"\b(?:in|during)\s+(20\d{2}|19\d{2})\b",
            lambda m: (date(int(m.group(1)), 1, 1), date(int(m.group(1)), 12, 31)),
        ),
    ]
    for pattern, make_range in rules:
        match = re.search(pattern, text)
        if match:
            start, end = make_range(match)
            period = f"on {start}" if start == end else f"from {start} to {end}"
            return start, end, period, (text[: match.start()] + " " + text[match.end() :])
    return None, None, "all available data", text


def _num(token: str) -> int:
    return int(token) if token.isdigit() else NUMBER_WORDS[token]


def _previous_month(today: date) -> tuple[date, date]:
    last_day = today.replace(day=1) - timedelta(1)
    return last_day.replace(day=1), last_day


def _month_range(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _last_month_named(month: int, today: date) -> tuple[date, date]:
    """'in March' means the most recent March that has started."""
    year = today.year if month <= today.month else today.year - 1
    return _month_range(year, month)


# ---------------------------------------------------------------------------
def interpret(question: str, search, known_values: dict[str, list[str]], layer, today: date) -> Interpretation:
    text = " " + question.lower().strip().rstrip("?.!") + " "
    notes = []

    start, end, period, text = _parse_time(text, today)

    # Grouping: "which city", "by county", "per month", "monthly"
    group = None
    match = re.search(r"\b(?:which|what|each|every|by|per|across|compare|all)\s+(?:irish\s+)?(\w+)", text)
    if match and match.group(1) in GROUP_WORDS:
        group = GROUP_WORDS[match.group(1)]
        text = text[: match.start()] + " " + text[match.end() :]
    elif re.search(r"\b(cities|towns|counties|provinces|months)\b", text):
        word = re.search(r"\b(cities|towns|counties|provinces|months)\b", text).group(1)
        group = GROUP_WORDS[word]  # "top 3 wettest cities"
        text = text.replace(word, " ")
    elif re.search(r"^\s*where\b", text):
        group = "city"  # "where did it rain the most"
    elif re.search(r"\bmonthly\b", text):
        group = "month"
    elif re.search(r"\bdaily\b", text):
        group = "date"

    # Places: "in Cork", "County Galway", "Munster" become filters
    filters: dict[str, list[str]] = {}
    for dim in ("province", "county", "city"):
        for value in sorted(known_values.get(dim, []), key=len, reverse=True):
            name = value.lower()
            if dim == "county":
                pattern = r"\b(?:county|co\.?)\s+" + re.escape(name) + r"\b"
            else:
                pattern = r"\b" + re.escape(name) + r"\b"
            if re.search(pattern, text):
                filters.setdefault(dim, []).append(value)
                text = re.sub(pattern, " ", text)
    text = re.sub(r"\b(?:irish|ireland|in|at|for|the)\b", " ", text)

    # Direction: highest / lowest ... ("maximum temperature" is a metric name, not a direction)
    descending = None
    for word in re.findall(r"[a-z]+", text):
        follows = re.search(rf"\b{word}\s+(temperature|temp|wind)", text)
        if word in ("max", "maximum", "min", "minimum") and follows:
            continue
        if word in DESC_WORDS:
            descending = True
            break
        if word in ASC_WORDS:
            descending = False
            break

    limit = 1
    top_n = re.search(r"\b(?:top|bottom)\s+(\d+|" + "|".join(NUMBER_WORDS) + r")\b", text)
    if top_n:
        limit = _num(top_n.group(1))
        text = text.replace(top_n.group(0), " ")

    # Metric: vector search on what is left of the question
    search_text = " ".join(w for w in re.findall(r"[a-z]+", text) if w not in PURE_DIRECTION)
    results = search.search(search_text or question, k=1)
    if not results or results[0][1] < MIN_SCORE:
        raise QuestionError("I could not match this question to any metric. Try GET /v2/search to see what exists.")
    metric_name, score = results[0]
    metric = layer.metrics[metric_name]

    if group and group not in metric.dimensions:
        notes.append(f"{metric.label} cannot be split by {group}, so the grouping was ignored")
        group = None
    for dim in list(filters):
        if dim not in metric.dimensions:
            notes.append(f"{metric.label} cannot be filtered by {dim}, so that filter was ignored")
            filters.pop(dim)

    query = MetricQuery(
        metric=metric_name,
        dimensions=[group] if group else [],
        filters=filters,
        start_date=start,
        end_date=end,
    )
    if group and descending is not None:
        query.order_by, query.descending, query.limit = "value", descending, limit
    elif group:
        query.limit = 100

    return Interpretation(query=query, score=score, period=period, notes=notes)


def answer_text(interpretation: Interpretation, label: str, unit: str, rows: list[dict]) -> str:
    """Write a one-sentence answer from the result rows."""
    q = interpretation.query
    label = label.lower()
    where = ""
    if q.filters:
        where = " in " + ", ".join(v for values in q.filters.values() for v in values)
    if not rows:
        return f"There is no data for {label}{where} ({interpretation.period})."

    if not q.dimensions:
        value = rows[0]["value"]
        if value is None:
            return f"There is no data for {label}{where} ({interpretation.period})."
        return f"{label.capitalize()}{where}: {value} {unit} ({interpretation.period})."

    dim = q.dimensions[0]
    if q.order_by == "value" and q.limit == 1:
        best = rows[0]
        word = "highest" if q.descending else "lowest"
        return f"{best[dim]} had the {word} {label}{where}: {best['value']} {unit} ({interpretation.period})."
    return f"{len(rows)} results for {label} by {dim}{where} ({interpretation.period})."
