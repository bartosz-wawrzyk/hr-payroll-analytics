/*
    Load parameters used by the warehouse procedures, written by the ETL before every load from
    config/parameters.yml (single source of truth) through etl.usp_set_load_parameters.

    Stored in the database, not passed only as procedure arguments, because:
      - the warehouse records which cutoff and contribution rate its facts were built with,
      - Power BI needs the same values (budget rule B3 uses the cutoff; stage 3.4 exposes them in rpt).
*/
IF OBJECT_ID(N'etl.load_parameter', N'U') IS NULL
CREATE TABLE etl.load_parameter
(
    parameter_name  VARCHAR(50)     NOT NULL,
    date_value      DATE            NULL,
    decimal_value   DECIMAL(18, 6)  NULL,
    source          NVARCHAR(200)   NOT NULL,   -- where the value came from (config file, command line)
    updated_at      DATETIME2(3)    NOT NULL CONSTRAINT DF_load_parameter_updated DEFAULT (SYSUTCDATETIME()),
    CONSTRAINT PK_load_parameter PRIMARY KEY CLUSTERED (parameter_name),
    CONSTRAINT CK_load_parameter_name CHECK (parameter_name IN ('data_cutoff_date', 'employer_contribution_rate')),
    -- Exactly one typed value per parameter.
    CONSTRAINT CK_load_parameter_value CHECK (
        (parameter_name = 'data_cutoff_date' AND date_value IS NOT NULL AND decimal_value IS NULL)
        OR (parameter_name = 'employer_contribution_rate' AND decimal_value IS NOT NULL AND date_value IS NULL)
    )
);
GO
