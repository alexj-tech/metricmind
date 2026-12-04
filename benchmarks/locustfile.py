"""Load test for MetricMind.  Normally started by benchmarks/run.py.

The task weights copy a realistic mix: most traffic is structured queries,
less is search and natural-language questions.
"""

import os
import random

from locust import HttpUser, between, task

TOKEN = os.getenv("BENCH_TOKEN", "")
CITIES = ["Dublin", "Cork", "Galway", "Limerick", "Waterford", "Sligo", "Kilkenny"]
QUESTIONS = [
    "Which Irish city had the highest average temperature yesterday?",
    "Which county was the windiest last month?",
    "How many rainy days in Galway this year?",
    "Top 3 wettest cities in Munster last 30 days",
    "Monthly rainfall in Cork",
]
SEARCHES = ["how much rain", "storm gusts", "frost", "humidity", "hottest day"]


class ApiUser(HttpUser):
    wait_time = between(0.05, 0.2)

    def on_start(self):
        if TOKEN:
            self.client.headers["Authorization"] = f"Bearer {TOKEN}"

    @task(4)
    def v1_query_by_province(self):
        self.client.post(
            "/v1/query",
            name="POST /v1/query",
            json={
                "metric": random.choice(["avg_temperature", "total_precipitation", "avg_wind_speed"]),
                "dimensions": ["province"],
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
            },
        )

    @task(3)
    def v2_top_cities(self):
        self.client.post(
            "/v2/query",
            name="POST /v2/query",
            json={
                "metric": "total_precipitation",
                "dimensions": ["city"],
                "start_date": "2026-09-01",
                "end_date": "2026-11-30",
                "order_by": "value",
                "order": "desc",
                "limit": 5,
            },
        )

    @task(2)
    def v2_city_month(self):
        self.client.post(
            "/v2/query",
            name="POST /v2/query",
            json={
                "metric": "avg_temperature",
                "dimensions": ["month"],
                "filters": {"city": [random.choice(CITIES)]},
                "start_date": "2024-01-01",
                "end_date": "2026-11-30",
            },
        )

    @task(2)
    def v2_search(self):
        self.client.get("/v2/search", name="GET /v2/search", params={"q": random.choice(SEARCHES)})

    @task(1)
    def v2_ask(self):
        self.client.post("/v2/ask", name="POST /v2/ask", json={"question": random.choice(QUESTIONS)})
