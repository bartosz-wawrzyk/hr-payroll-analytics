/*
    Rejected source records (ADR-013). Filled by the Python validation in stage 4; read by the typed stg views,
    which exclude every listed row. A row is identified by the staging batch (load_run_id) and its line in the
    file (source_row), so no business data is copied. One row per broken rule: a record can break several.
*/

IF OBJECT_ID(N'etl.rejected_records', N'U') IS NULL
CREATE TABLE etl.rejected_records
(
    load_run_id   INT            NOT NULL,   -- etl.run_log.run_id of the staging load that holds the row
    table_name    SYSNAME        NOT NULL,   -- stg table = source file name without .csv
    source_row    INT            NOT NULL,
    rule_code     VARCHAR(10)    NOT NULL,   -- e.g. D03; full list in docs/04_source_data_spec.md, section 5
    reason        NVARCHAR(400)  NOT NULL,
    row_payload   NVARCHAR(MAX)  NULL,       -- the raw row as JSON; staging is replaced by the next load
    detected_at   DATETIME2(3)   NOT NULL CONSTRAINT DF_rejected_records_detected DEFAULT (SYSUTCDATETIME()),
    -- Clustered on the lookup used by the views' NOT EXISTS.
    CONSTRAINT PK_rejected_records PRIMARY KEY CLUSTERED (load_run_id, table_name, source_row, rule_code),
    CONSTRAINT FK_rejected_records_run FOREIGN KEY (load_run_id) REFERENCES etl.run_log (run_id),
    CONSTRAINT CK_rejected_records_row CHECK (source_row >= 1)
);
GO
