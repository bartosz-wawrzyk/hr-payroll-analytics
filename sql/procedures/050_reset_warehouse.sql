/*
    Empties the facts and DimEmployee before a full rebuild (python -m src.etl.run --mode full, ADR-019).
    The other dimensions stay: their loads reconcile them, and the static ones have no source file.
    TRUNCATE needs ALTER permission, which the ETL login does not have (ADR-012), so the procedure runs as its owner.
    One transaction: either everything is empty or nothing changed.
*/
CREATE OR ALTER PROCEDURE dwh.usp_reset_warehouse
WITH EXECUTE AS OWNER
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    BEGIN TRY
        BEGIN TRANSACTION;
        TRUNCATE TABLE dwh.FactBudget;
        TRUNCATE TABLE dwh.FactEmployment;
        TRUNCATE TABLE dwh.FactPayroll;
        TRUNCATE TABLE dwh.FactAttendance;
        TRUNCATE TABLE dwh.FactAbsence;
        TRUNCATE TABLE dwh.FactTermination;
        DELETE FROM dwh.DimEmployee WHERE employee_key <> -1;   -- referenced by foreign keys: TRUNCATE is not allowed
        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;
END;
GO
