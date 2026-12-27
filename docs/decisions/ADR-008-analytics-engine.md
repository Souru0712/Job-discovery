# ADR-008: dbt on DuckDB over Parquet exports

Status: accepted · proposed and approved 2026-12-26 · Requirements: F18, F20

## Problem
Build trends and funnels without slowing or endangering operational data.

## Requirements
Tested SQL models, reproducible inputs, and output that Power BI and Excel can read.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| dbt on PostgreSQL | One engine, always current | Analytical load on the operational database; no practice with columnar storage |
| DuckDB attached to live PostgreSQL | No export step | Results change while models run; past runs cannot be reproduced |
| **DuckDB on dated Parquet exports** | Fixed inputs, fast scans, no load on PostgreSQL | An extra step; data is as old as the last export |
| Spark | Scales across machines | Heavy for one laptop and this volume |

## Decision
Export the needed Silver tables to dated Parquet, build models with dbt on DuckDB, and publish Gold as Parquet, CSV and Excel.

## Rationale
Dated inputs make a report reproducible. DuckDB allows only one writing process per database file, so tools read the published Parquet and cannot block the pipeline.

## Trade-offs
Data is stored again and is up to a day old. Full exports are simple but will become wasteful as tables grow.

## Validation
dbt tests; Gold and PostgreSQL job counts must match; `stage_duration_seconds` for export and build.

## Reconsider when
Exports take longer than 2 minutes (export changes only), or a workload no longer fits in memory on this machine. Measure before considering Spark.

## In an interview
"PostgreSQL handles transactions, DuckDB handles scans. A dated Parquet export sits between them, so a report can be rebuilt exactly."
