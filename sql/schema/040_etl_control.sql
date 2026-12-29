/*
    ETL control tables. Times are UTC (SYSUTCDATETIME).
    Tables are created only when missing: they hold the history of runs and must survive a re-run of setup.
    rows_loaded: rows written to staging (STAGING) or inserted and updated in the warehouse (FULL, INCREMENTAL).
*/

IF OBJECT_ID(N'etl.run_log', N'U') IS NULL
CREATE TABLE etl.run_log
(
    run_id        INT IDENTITY(1, 1) NOT NULL,
    run_type      VARCHAR(20)     NOT NULL,              -- STAGING = src.etl.load_staging alone, else src.etl.run
    source_path   NVARCHAR(400)   NOT NULL,
    host_name     NVARCHAR(128)   NOT NULL CONSTRAINT DF_run_log_host DEFAULT (HOST_NAME()),
    started_at    DATETIME2(3)    NOT NULL CONSTRAINT DF_run_log_started DEFAULT (SYSUTCDATETIME()),
    finished_at   DATETIME2(3)    NULL,
    duration_ms   AS (DATEDIFF_BIG(MILLISECOND, started_at, finished_at)),
    status        VARCHAR(10)     NOT NULL CONSTRAINT DF_run_log_status DEFAULT ('RUNNING'),
    rows_read     BIGINT          NULL,
    rows_loaded   BIGINT          NULL,
    rows_rejected BIGINT          NULL,
    error_message NVARCHAR(4000)  NULL,
    CONSTRAINT PK_run_log PRIMARY KEY CLUSTERED (run_id),
    CONSTRAINT CK_run_log_status CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    CONSTRAINT CK_run_log_type CHECK (run_type IN ('STAGING', 'FULL', 'INCREMENTAL')),
    CONSTRAINT CK_run_log_finished CHECK (finished_at IS NULL OR finished_at >= started_at),
    -- A finished run has an end time; a failed run says why.
    CONSTRAINT CK_run_log_end_state CHECK (
        (status = 'RUNNING' AND finished_at IS NULL)
        OR (status = 'SUCCEEDED' AND finished_at IS NOT NULL)
        OR (status = 'FAILED' AND finished_at IS NOT NULL AND error_message IS NOT NULL)
    ),
    CONSTRAINT CK_run_log_rows CHECK (
        (rows_read IS NULL OR rows_read >= 0)
        AND (rows_loaded IS NULL OR rows_loaded >= 0)
        AND (rows_rejected IS NULL OR rows_rejected >= 0)
    )
);
GO

/*
    One row per source file loaded into staging. Written in the same transaction as the staging rows,
    so it always describes exactly what is in stg (a rolled-back load leaves no row here).
*/
IF OBJECT_ID(N'etl.stg_load_log', N'U') IS NULL
CREATE TABLE etl.stg_load_log
(
    run_id        INT            NOT NULL,
    table_name    SYSNAME        NOT NULL,
    source_file   NVARCHAR(400)  NOT NULL,
    file_sha256   CHAR(64)       NOT NULL,
    file_bytes    BIGINT         NOT NULL,
    rows_in_file  INT            NOT NULL,
    rows_loaded   INT            NOT NULL,
    started_at    DATETIME2(3)   NOT NULL,
    finished_at   DATETIME2(3)   NOT NULL,
    CONSTRAINT PK_stg_load_log PRIMARY KEY CLUSTERED (run_id, table_name),
    CONSTRAINT FK_stg_load_log_run FOREIGN KEY (run_id) REFERENCES etl.run_log (run_id),
    -- Reconciliation invariant: staging holds every data row of the file, no more, no less.
    CONSTRAINT CK_stg_load_log_reconciled CHECK (rows_loaded = rows_in_file),
    CONSTRAINT CK_stg_load_log_time CHECK (finished_at >= started_at)
);
GO

/*
    TRUNCATE needs ALTER permission on the table. Instead of granting ALTER on stg (which would also allow
    DROP/ALTER TABLE), the ETL login executes this procedure, which runs as its owner and accepts only
    names of existing tables in schema stg. Dynamic SQL is unavoidable: TRUNCATE takes no variable.
*/
CREATE OR ALTER PROCEDURE etl.usp_truncate_staging_table
    @table_name SYSNAME
WITH EXECUTE AS OWNER
AS
BEGIN
    SET NOCOUNT ON;

    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE schema_id = SCHEMA_ID(N'stg') AND name = @table_name)
    BEGIN
        DECLARE @msg NVARCHAR(2048) = CONCAT(N'stg.', @table_name, N' is not a staging table.');
        THROW 50001, @msg, 1;
    END;

    DECLARE @sql NVARCHAR(400) = N'TRUNCATE TABLE stg.' + QUOTENAME(@table_name) + N';';
    EXEC sys.sp_executesql @sql;
END;
GO
