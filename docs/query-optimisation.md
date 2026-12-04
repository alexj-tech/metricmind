# Query optimisation

All numbers come from `python -m scripts.explain` on PostgreSQL 16 with 219,160 rows
(40 cities × 15 years). The full output is in [explain-output.txt](explain-output.txt).
Each time is the median `Execution Time` of 15 `EXPLAIN (ANALYZE, BUFFERS)` runs.

## The table

`fact_weather_daily` has the primary key `(city_id, obs_date)`. Almost every API request
filters on a date range, so the question was: do we need a separate index on `obs_date`?

## Findings

| Query | Without `idx_weather_date` | With `idx_weather_date (obs_date, city_id)` |
|---|---|---|
| Q1: highest average temperature by city, last 30 days | 0.38 ms, nested loop over the 40 cities using the **primary key** | 0.38 ms, same plan |
| Q2: total precipitation per day for all of Ireland, last 30 days | 5.93 ms, **parallel sequential scan** of all rows | 0.27 ms, bitmap index scan (**22× faster**) |

**Q1** does not need the new index. The query joins `dim_city`, so PostgreSQL loops over the
40 cities and, for each one, reads only 30 rows through the primary key `(city_id, obs_date)`.

**Q2** has no city dimension, so there is no join to drive the query. The primary key starts
with `city_id`, so it cannot be used for a date range alone, and PostgreSQL scans the whole table
and throws away 99.5 % of the rows. An index that **starts with `obs_date`** fixes this.

The column order of the new index matters: `(obs_date, city_id)` serves date-range scans, while the
primary key `(city_id, obs_date)` serves per-city lookups. Together they cover both query shapes
that the SQL builder produces.

## A second lesson: statistics

On the first run, `dim_city` had no statistics yet. PostgreSQL guessed 560 rows instead of 40,
chose a hash join with a sequential scan for Q1, and the query took about 6.7 ms instead of
0.4 ms. Since then, the seed script runs `ANALYZE` on both tables after loading data.

## Effect on the API

The SQL builder only joins `dim_city` when a city, county or province is requested
(`test_join_only_when_needed`), so Q2-style queries are common: every query by `date` or `month`
for all of Ireland. With 15 years of data the API stays at P95 ≈ 45 ms under 50 concurrent
users (see [the benchmark](../benchmarks/results/RESULTS.md)).

## Limits

The data set is small enough to fit in memory, so these timings do not include disk reads. On a
much bigger table, partitioning by year or a BRIN index on `obs_date` would be the next things to test.
