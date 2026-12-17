# Performance Report

Stage 3.3b: analytic indexes of the warehouse, chosen by measurement. Decision: ADR-016.
Raw results (per variant: `summary.md`, `results.csv`, actual plans `plans/*.sqlplan`): `docs/performance/<variant>/`.

## 1. Method

| Item | Setting |
|------|---------|
| Data | full profile, clean, cutoff 2026-11-30: FactAttendance 1,006,247 rows, FactPayroll 54,472, FactEmployment 54,530, FactAbsence 32,822, FactBudget 1,854, FactTermination 559 |
| Environment | SQL Server 2022 in Docker on the author's Windows 11 laptop |
| Procedure per variant | `python -m src.performance.experiment --variant <v> --recreate-database`: rebuild the database, create the variant's indexes on empty tables, load the extract 2026-09-30, load the whole window, re-run the load (no changes), then the benchmark |
| Queries | 7 report-like queries, `sql/queries/benchmark/q01-q07` (filters through dimensions, as Power BI does) |
| Measurement | warm cache, 1 warm-up + 5 measured runs per query, medians; `SET STATISTICS IO, TIME, XML` |
| Main metric | logical reads (8 KB pages, incl. LOB/columnstore): deterministic and comparable between machines. Times are indicative (one laptop, milliseconds, other load possible) |
| ETL timings | one run per variant, client clock: indicative, differences under about 1 s are within noise |

Variants (all on `dwh.FactAttendance`, the only fact above 1,000 pages):

| Variant | Indexes besides the clustered primary key `(date_key, employee_id)` |
|---------|------------------------------------------------------------------------|
| baseline | none |
| btree | `IX_FactAttendance_employee (employee_id, date_key) INCLUDE (department_key, regular_hours, overtime_hours)`, `IX_FactAttendance_department (department_key, date_key) INCLUDE (employee_id, overtime_hours)` |
| columnstore | `NCCI_FactAttendance` nonclustered columnstore on 8 columns |

## 2. Results: queries

| Query | Logical reads baseline / btree / columnstore | Elapsed ms | CPU ms |
|-------|---------------------------------------------|-----------:|-------:|
| q01 payroll cost by department × month (2025) | 956 / 956 / 956 | 15 / 15 / 15 | 14 / 14 / 14 |
| q02 overtime by location × month (2025, 211,644 attendance rows) | 4,129 / 4,135 / **262** | 22 / 23 / **10** | 129 / 134 / **9** |
| q03 overtime of one department, all years (188,359 rows) | 10,651 / 1,039 / **258** | 27 / 45 / **11** | 199 / 43 / **10** |
| q04 attendance history of one employee (1,085 rows) | 5,612 / **21** / 298 | 3 / 2 / 2 | 2 / 2 / 1 |
| q05 headcount and FTE by department × month | 600 / 600 / 600 | 21 / 21 / 21 | 19 / 20 / 20 |
| q06 absence by type × location (2025) | 447 / 447 / 447 | 10 / 10 / 10 | 9 / 8 / 8 |
| q07 budget vs actual (2025) | 997 / 997 / 997 | 12 / 12 / 13 | 10 / 10 / 10 |

Observations from the plans:
- **q04 baseline**: 5,612 reads for 1,085 rows because the optimizer seeks the clustered index once per calendar day (1,826 seeks, `date_key` leads the key). The btree index turns this into one range seek (21 reads).
- **q03 btree is slower than baseline** (45 vs 27 ms) despite 10× fewer reads: the seek plan runs serially in row mode, while the baseline scan runs in parallel batch mode (199 ms CPU on several cores). Fewer reads is not automatically less elapsed time; CPU per query did drop (199 → 43 ms).
- **columnstore**: q02 and q03 read 16× and 41× fewer pages and use 14-20× less CPU; segment elimination and batch mode do the work. q04 stays at 2 ms (298 reads), so the employee index of the btree variant brings no user-visible gain.
- q01, q05, q06, q07 read small facts (< 1,000 pages) and do not change: no index on those tables.
- Missing-index suggestions: none in baseline and btree; with columnstore the optimizer suggests `(employee_id) INCLUDE (...)` for q04 (impact 87.5 %). Rejected: 53 MB and slower inserts for a 2 ms query.

## 3. Results: storage and ETL

| Metric | baseline | btree | columnstore |
|--------|---------:|------:|------------:|
| FactAttendance size (MB) | 80.7 | 176.0 | 141.6 |
| of which analytic indexes (MB) | 0 | 95.3 | 60.9 measured right after the load; compressed data 1.8 (see below) |
| Staging load, extract (s) | 8.7 | 8.7 | 9.1 |
| Warehouse load, extract = inserts (s) | 8.1 | 11.7 | 10.6 |
| Post-load compression (s) | – | – | 1.7 |
| Warehouse load, whole window = incremental (s) | 7.2 | 7.6 | 7.9 |
| Warehouse load, idempotent re-run (s) | 5.2 | 5.2 | 5.6 |

- Both variants make the first (insert-heavy) load slower: btree by 3.6 s, columnstore by 4.2 s including the compression; incremental and idempotent runs differ by less than the noise of a single run.
- The 60.9 MB of the columnstore index were measured right after the loads and are mostly **not columnstore data**. Rows inserted by a load first land in rowstore delta rowgroups; the compression turns them into compressed rowgroups and leaves the delta groups as TOMBSTONE until the background tuple mover deallocates them. Verified after the final load with `sys.dm_db_column_store_row_group_physical_stats`:

  | State | Rowgroups | Rows | MB |
  |-------|----------:|-----:|---:|
  | COMPRESSED | 2 | 1,006,247 | 1.8 |
  | TOMBSTONE | 1 | 39,500 | 2.3 |

  The compressed data of 1,006,247 attendance rows take **1.8 MB** (segments; dictionaries come on top), against 80.7 MB of the rowstore table and 95.3 MB of the B-tree pair. The tombstone is the delta group of the incremental load (39,500 rows), already compressed and waiting for cleanup.
- Every load adds its rows as a new compressed rowgroup (here: 966,747 + 39,500 rows). Monthly loads of about 20,000 rows would accumulate many small rowgroups, which compress worse and weaken rowgroup elimination. Mitigation: a periodic `ALTER INDEX ... REORGANIZE` (merges small rowgroups) or `REBUILD`, e.g. quarterly, measured like any other change.

## 4. Decision

Adopt **`NCCI_FactAttendance`** (ADR-016): largest gain on the aggregations the reports are built from (q02, q03), one index instead of two, compressed data of 1.8 MB instead of 95.3 MB for the btree pair, similar ETL cost. The ETL compresses the columnstore delta rowgroups at the end of every fact load (`dwh.usp_maintain_columnstore`).

## 5. Limits of these results

- The absolute times are milliseconds: at this data size no variant changes what a user waits for. The value is the method and readiness for growth (the attendance fact grows by about 250,000 rows a year).
- Power BI in Import mode reads whole tables during refresh; analytic indexes speed up SQL queries (analyses, notebook, DirectQuery), not an Import refresh.
- Warm cache only; cold-cache (physical I/O) timings were not measured.
- One machine, one ETL run per variant.

## 6. Confirmation after adoption

Same data and queries, the index created by `setup_db` and compressed by the warehouse load itself (`docs/performance/final/`):

| Query | Logical reads | Elapsed ms | CPU ms |
|-------|--------------:|-----------:|-------:|
| q01 | 956 | 15 | 13 |
| q02 | 253 | 10 | 9 |
| q03 | 276 | 11 | 9 |
| q04 | 342 | 2 | 2 |
| q05 | 600 | 22 | 21 |
| q06 | 447 | 10 | 8 |
| q07 | 997 | 12 | 11 |

q02-q04 differ slightly from the experiment (262 / 258 / 298) because the rowgroups are laid out differently: the experiment compressed all rows after both loads, the ETL compresses after each load (two rowgroups).

