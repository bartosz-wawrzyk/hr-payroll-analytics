/*
    Watermarks (sql/schema/095_etl_watermark.sql, ADR-020).
    usp_assert_extract_not_older stops an incremental run when a file is older than the one loaded last, or holds no
    readable change date any more. Error 50114.
*/
CREATE OR ALTER PROCEDURE etl.usp_assert_extract_not_older
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @older NVARCHAR(1500);

    SELECT @older = STRING_AGG(CONCAT(w.table_name, N' ', ISNULL(CONVERT(NVARCHAR(10), x.extract_date, 23), N'no date'),
                                      N' < ', CONVERT(NVARCHAR(10), w.watermark_date, 23)), N', ')
                    WITHIN GROUP (ORDER BY w.table_name)
    FROM etl.watermark AS w
    LEFT JOIN etl.v_extract_date AS x ON x.table_name = w.table_name
    WHERE x.extract_date IS NULL OR x.extract_date < w.watermark_date;

    IF @older IS NOT NULL
    BEGIN
        DECLARE @msg NVARCHAR(2048) = CONCAT(N'The extract is older than the last load: ', @older,
                                             N'. Load a current extract or rebuild with --mode full.');
        THROW 50114, @msg, 1;
    END;
END;
GO

-- Replaces all watermarks with the dates of the batch in staging. After a full rebuild they may move back.
CREATE OR ALTER PROCEDURE etl.usp_set_watermarks
    @run_id INT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF NOT EXISTS (SELECT 1 FROM stg.calendar WHERE load_run_id = @run_id)
    BEGIN
        DECLARE @msg NVARCHAR(2048) = CONCAT(N'Batch ', @run_id, N' is not in staging; watermarks are unchanged.');
        THROW 50111, @msg, 1;
    END;

    BEGIN TRY
        BEGIN TRANSACTION;
        DELETE FROM etl.watermark;
        INSERT INTO etl.watermark (table_name, watermark_date, run_id)
        SELECT table_name, extract_date, @run_id FROM etl.v_extract_date;
        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        THROW;
    END CATCH;
END;
GO
