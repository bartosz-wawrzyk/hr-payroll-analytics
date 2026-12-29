/*
    Detail of a pipeline run (ADR-019). etl.run_log has one row per run; these tables say where the time went, where
    a run failed and what it changed. Written by src/etl/run.py on a separate connection, so they survive a rollback.
*/

IF OBJECT_ID(N'etl.run_step', N'U') IS NULL
CREATE TABLE etl.run_step
(
    run_id        INT             NOT NULL,
    step_number   TINYINT         NOT NULL,
    step_name     VARCHAR(20)     NOT NULL,
    started_at    DATETIME2(3)    NOT NULL CONSTRAINT DF_run_step_started DEFAULT (SYSUTCDATETIME()),
    finished_at   DATETIME2(3)    NULL,
    duration_ms   AS (DATEDIFF_BIG(MILLISECOND, started_at, finished_at)),
    status        VARCHAR(10)     NOT NULL CONSTRAINT DF_run_step_status DEFAULT ('RUNNING'),
    detail        NVARCHAR(4000)  NULL,                 -- short result, or the reason of a failure
    CONSTRAINT PK_run_step PRIMARY KEY CLUSTERED (run_id, step_number),
    CONSTRAINT FK_run_step_run FOREIGN KEY (run_id) REFERENCES etl.run_log (run_id),
    CONSTRAINT CK_run_step_status CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    CONSTRAINT CK_run_step_end_state CHECK (
        (status = 'RUNNING' AND finished_at IS NULL)
        OR (status = 'SUCCEEDED' AND finished_at IS NOT NULL)
        OR (status = 'FAILED' AND finished_at IS NOT NULL AND detail IS NOT NULL)
    )
);
GO

IF OBJECT_ID(N'etl.run_table_change', N'U') IS NULL
CREATE TABLE etl.run_table_change
(
    run_id         INT      NOT NULL,
    table_name     SYSNAME  NOT NULL,                   -- table in dwh
    rows_inserted  INT      NOT NULL,
    rows_updated   INT      NOT NULL,
    rows_deleted   INT      NOT NULL,
    rows_skipped   INT      NOT NULL,                   -- valid source rows dated after the cutoff
    CONSTRAINT PK_run_table_change PRIMARY KEY CLUSTERED (run_id, table_name),
    CONSTRAINT FK_run_table_change_run FOREIGN KEY (run_id) REFERENCES etl.run_log (run_id)
);
GO
