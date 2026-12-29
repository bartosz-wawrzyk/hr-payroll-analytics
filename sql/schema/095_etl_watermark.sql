/*
    Watermark per source file (ADR-020): the latest change date of the extract loaded last. An incremental run refuses
    an extract with an older one. Replaced after every load of the facts, so it always describes the warehouse content.
    locations and calendar have no change date and no watermark.
*/

IF OBJECT_ID(N'etl.watermark', N'U') IS NULL
CREATE TABLE etl.watermark
(
    table_name      SYSNAME       NOT NULL,             -- stg table = source file name without .csv
    watermark_date  DATE          NOT NULL,
    run_id          INT           NOT NULL,
    updated_at      DATETIME2(3)  NOT NULL CONSTRAINT DF_watermark_updated DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_watermark PRIMARY KEY CLUSTERED (table_name),
    CONSTRAINT FK_watermark_run FOREIGN KEY (run_id) REFERENCES etl.run_log (run_id)
);
GO

/*
    Latest change date per file of the batch in staging. All readable rows count, also rejected ones: whether a row is
    valid says nothing about the age of the extract. A date in the future is an error of the source; as a watermark it
    would block every later extract, so it is ignored (one day of tolerance for the time zone).
*/
CREATE OR ALTER VIEW etl.v_extract_date
AS
SELECT table_name, extract_date = MAX(d.change_date)
FROM (
    SELECT N'departments' AS table_name, modified_at AS raw_date FROM stg.departments
    UNION ALL SELECT N'positions',      modified_at FROM stg.positions
    UNION ALL SELECT N'employees',      modified_at FROM stg.employees
    UNION ALL SELECT N'employment',     modified_at FROM stg.employment
    UNION ALL SELECT N'salary_history', modified_at FROM stg.salary_history
    UNION ALL SELECT N'terminations',   modified_at FROM stg.terminations
    UNION ALL SELECT N'payroll',        modified_at FROM stg.payroll
    UNION ALL SELECT N'attendance',     work_date   FROM stg.attendance
    UNION ALL SELECT N'absences',       modified_at FROM stg.absences
    UNION ALL SELECT N'budget',         modified_at FROM stg.budget
) AS s
CROSS APPLY (
    SELECT change_date = CASE WHEN s.raw_date COLLATE Latin1_General_BIN LIKE '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                              THEN TRY_CONVERT(DATE, s.raw_date, 23) END
) AS d
WHERE d.change_date <= DATEADD(DAY, 1, CAST(SYSUTCDATETIME() AS DATE))
GROUP BY table_name;
GO
