/*
    Loads all facts after the dimensions, and the whole warehouse in one call.
    Each procedure commits its own transaction; the first failure stops the sequence and is re-raised.
    Every procedure returns one result row: table_name, inserted, updated, deleted, skipped.
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_facts
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    EXEC dwh.usp_load_fact_budget;
    EXEC dwh.usp_load_fact_employment;
    EXEC dwh.usp_load_fact_payroll;
    EXEC dwh.usp_load_fact_attendance;
    EXEC dwh.usp_load_fact_absence;
    EXEC dwh.usp_load_fact_termination;
    EXEC dwh.usp_maintain_columnstore;   -- compress rows loaded into columnstore delta groups (ADR-016)
END;
GO

CREATE OR ALTER PROCEDURE dwh.usp_load_warehouse
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    EXEC dwh.usp_load_dimensions;   -- facts reference the dimension versions loaded here
    EXEC dwh.usp_load_facts;
END;
GO
