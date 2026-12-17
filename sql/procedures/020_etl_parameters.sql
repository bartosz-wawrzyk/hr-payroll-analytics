/*
    Load parameters (sql/schema/080_etl_parameters.sql).
    usp_set_load_parameters validates and stores them; usp_get_load_parameters returns them or stops the load.
*/
CREATE OR ALTER PROCEDURE etl.usp_set_load_parameters
    @data_cutoff_date            DATE,
    @employer_contribution_rate  DECIMAL(18, 6),
    @source                      NVARCHAR(200)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @msg NVARCHAR(2048);

    -- Facts contain closed months only (KPI definitions, "incomplete period").
    IF @data_cutoff_date IS NULL OR @data_cutoff_date <> EOMONTH(@data_cutoff_date)
    BEGIN
        SET @msg = CONCAT(N'data_cutoff_date must be the last day of a month, got ', @data_cutoff_date, N'.');
        THROW 50110, @msg, 1;
    END;
    IF @employer_contribution_rate IS NULL OR @employer_contribution_rate < 0 OR @employer_contribution_rate >= 1
        THROW 50110, N'employer_contribution_rate must be a ratio between 0 and 1 (e.g. 0.2048).', 1;

    BEGIN TRANSACTION;
    DELETE FROM etl.load_parameter WHERE parameter_name IN ('data_cutoff_date', 'employer_contribution_rate');
    INSERT INTO etl.load_parameter (parameter_name, date_value, decimal_value, source)
    VALUES ('data_cutoff_date', @data_cutoff_date, NULL, @source),
           ('employer_contribution_rate', NULL, @employer_contribution_rate, @source);
    COMMIT TRANSACTION;
END;
GO

CREATE OR ALTER PROCEDURE etl.usp_get_load_parameters
    @data_cutoff_date            DATE OUTPUT,
    @employer_contribution_rate  DECIMAL(18, 6) OUTPUT
AS
BEGIN
    SET NOCOUNT ON;

    SELECT @data_cutoff_date = date_value FROM etl.load_parameter WHERE parameter_name = 'data_cutoff_date';
    SELECT @employer_contribution_rate = decimal_value
    FROM etl.load_parameter WHERE parameter_name = 'employer_contribution_rate';

    IF @data_cutoff_date IS NULL OR @employer_contribution_rate IS NULL
        THROW 50110, N'Load parameters are not set: run the load through python -m src.etl.load_warehouse.', 1;

    IF NOT EXISTS (SELECT 1 FROM dwh.DimDate WHERE [date] = @data_cutoff_date)
    BEGIN
        DECLARE @msg NVARCHAR(2048) = CONCAT(N'data_cutoff_date ', @data_cutoff_date, N' is not in dwh.DimDate.');
        THROW 50110, @msg, 1;
    END;
END;
GO
