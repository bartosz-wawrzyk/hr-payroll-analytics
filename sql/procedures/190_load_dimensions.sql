/*
    Loads all source-driven dimensions in dependency order (docs/03_architecture.md, section 4).
    DimContractType and DimAbsenceType are static (sql/schema/100_dwh_dimensions.sql) and need no load.
    Each procedure commits its own transaction; the first failure stops the sequence and is re-raised.
    Returns one result set per dimension: table_name, inserted, updated, deleted, skipped.
*/
CREATE OR ALTER PROCEDURE dwh.usp_load_dimensions
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    EXEC dwh.usp_load_dim_date;
    EXEC dwh.usp_load_dim_location;
    EXEC dwh.usp_load_dim_department;
    EXEC dwh.usp_load_dim_position;
    EXEC dwh.usp_load_dim_employee;   -- references the dimensions above
END;
GO
