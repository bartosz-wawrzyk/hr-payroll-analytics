/*
    Removes the rejections of the batch that is in staging now, so that a repeated validation replaces its own
    result instead of failing on the primary key. Rejections of earlier batches are history and cannot be removed:
    the ETL login has no DELETE permission (ADR-012), and this procedure refuses every other batch. Error 50111.
*/
CREATE OR ALTER PROCEDURE etl.usp_clear_rejected_records
    @load_run_id INT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    -- All staging tables are loaded in one transaction (ADR-010); the calendar is never empty.
    IF NOT EXISTS (SELECT 1 FROM stg.calendar WHERE load_run_id = @load_run_id)
    BEGIN
        DECLARE @msg NVARCHAR(2048) = CONCAT(N'Batch ', @load_run_id, N' is not in staging; its rejections are kept.');
        THROW 50111, @msg, 1;
    END;

    DELETE FROM etl.rejected_records WHERE load_run_id = @load_run_id;
END;
GO
