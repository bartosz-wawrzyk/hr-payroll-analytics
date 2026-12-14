# Architecture Decisions

Format: context → decision → consequences. Status: **Accepted** unless noted.

## ADR-001: SQL Server as the database
- **Context:** the source spec listed PostgreSQL in the stack table by mistake; the architecture and setup sections specify SQL Server.
- **Decision (confirmed):** Microsoft SQL Server (Developer edition, free; Docker image available).
- **Why:** native Power BI integration, T-SQL `MERGE` and SQL Server Agent/Task Scheduler fit the Windows toolchain, strong demand in the target job market.
- **Consequences:** Power BI Desktop requires Windows anyway; T-SQL syntax throughout; PostgreSQL port is out of scope.

## ADR-002: Hybrid ETL — Python for validation, T-SQL for loading
- **Decision:** pandas validates and rejects; set-based T-SQL loads dimensions, facts and SCD2.
- **Why:** pandas is the right tool for row-level defect detection; the database is the right tool for set-based merges and keeps transactions in one place.
- **Consequences:** logic lives in two languages; boundary is explicit (Python never writes to `dwh`, only to `stg`, `etl`).

## ADR-003: Star schema
- **Decision:** Kimball-style star schema.
- **Why:** matches Power BI's model, simple DAX, good scan performance.
- **Consequences:** some denormalization (department key duplicated on facts).

## ADR-004: SCD2 only on DimEmployee tracked attributes
- **Decision:** SCD2 for department, position, location, contract type. Other dimensions are Type 1.
- **Why:** employee movement is the only change that must alter historical cost attribution. SCD2 everywhere adds complexity without analytical value.
- **Consequences:** a department rename or closure is not versioned (accepted limitation).

## ADR-005: Monthly snapshot fact for employment
- **Decision:** `FactEmployment` at employee × month grain with `avg_fte`.
- **Why:** consistent grain with payroll; turnover and cost per FTE need period-based FTE; avoids point-in-time scans of employment history.
- **Consequences:** daily headcount is not available; month-end snapshot is the reporting standard.

## ADR-006: Absence events split by month at load
- **Decision:** an absence spanning two months becomes two fact rows.
- **Why:** otherwise monthly absence rate is wrong at month boundaries.
- **Consequences:** event count ≠ row count; distinct event id kept for event-level analysis.

## ADR-007: Windows Task Scheduler, no Airflow
- **Decision:** Task Scheduler for scheduling.
- **Why:** one job, one machine; an orchestrator adds infrastructure without benefit.
- **Consequences:** no DAG UI, no retries — compensated by idempotent loads and `etl.run_log`.

## ADR-008: SQL Server runs in Docker; Python runs locally
- **Decision:** SQL Server 2022 Developer in a Docker container (`docker-compose.yml`). Python runs in a local virtualenv. Not everything is containerized.
- **Why:** one command gives any reviewer an identical database; the same image runs as a service in GitHub Actions for integration tests; nothing is installed on the host.
- **Consequences:** requires Docker Desktop with WSL2 on Windows and ~2 GB RAM for the container. Power BI Desktop connects to `localhost,1433`. ETL uses a dedicated least-privilege login, not `sa`.

## ADR-009: Budget grain = department × location × month
- **Context:** the spec defined budget at department × month. A location slicer would then make the budget page unusable or misleading.
- **Decision:** add location to the budget grain. Position and contract type stay out.
- **Why:** removes a false-variance risk for a negligible cost (~2,000 rows).
- **Consequences:** generator must produce a budget per department-location pair; filters below the grain return BLANK (rule B2).
