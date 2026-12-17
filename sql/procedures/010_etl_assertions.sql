/*
    Guard used by every warehouse load before it reads a typed staging view (ADR-013).
    A non-rejected row whose value could not be converted means the validation missed something:
    the load stops instead of writing NULL. Error 50020.
    Dynamic SQL is required because the view name is a parameter; only existing stg.v_* views are accepted.
*/
CREATE OR ALTER PROCEDURE etl.usp_assert_no_type_errors
    @view_name SYSNAME
AS
BEGIN
    SET NOCOUNT ON;

    IF @view_name NOT LIKE N'v[_]%'
       OR NOT EXISTS (SELECT 1 FROM sys.views WHERE schema_id = SCHEMA_ID(N'stg') AND name = @view_name)
    BEGIN
        DECLARE @bad NVARCHAR(2048) = CONCAT(N'stg.', @view_name, N' is not a typed staging view.');
        THROW 50001, @bad, 1;
    END;

    DECLARE @errors BIGINT, @first_row INT;
    DECLARE @sql NVARCHAR(400) =
        N'SELECT @errors = COUNT_BIG(*), @first_row = MIN(source_row) FROM stg.' + QUOTENAME(@view_name)
        + N' WHERE has_type_error = 1;';
    EXEC sys.sp_executesql @sql, N'@errors BIGINT OUTPUT, @first_row INT OUTPUT',
         @errors = @errors OUTPUT, @first_row = @first_row OUTPUT;

    IF @errors > 0
    BEGIN
        DECLARE @msg NVARCHAR(2048) = CONCAT(
            N'stg.', @view_name, N': ', @errors, N' non-rejected rows with values that cannot be converted ',
            N'(first source_row ', @first_row, N'). Reject them in the validation step or fix the source.');
        THROW 50020, @msg, 1;
    END;
END;
GO
