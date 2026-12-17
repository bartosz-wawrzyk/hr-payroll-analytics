/*
    Compresses the delta rowgroups of every columnstore index in dwh after a load (ADR-016).
    Without it, freshly loaded rows stay in rowstore delta groups until the background tuple mover runs,
    and queries read them row by row.
    ALTER INDEX needs ALTER permission on the table, which the ETL login does not have (ADR-012): the procedure
    runs as its owner and touches only columnstore indexes in schema dwh that have OPEN or CLOSED rowgroups.
*/
CREATE OR ALTER PROCEDURE dwh.usp_maintain_columnstore
WITH EXECUTE AS OWNER
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @sql NVARCHAR(600);

    DECLARE indexes CURSOR LOCAL FAST_FORWARD FOR
        SELECT N'ALTER INDEX ' + QUOTENAME(i.name) + N' ON dwh.' + QUOTENAME(t.name)
               + N' REORGANIZE WITH (COMPRESS_ALL_ROW_GROUPS = ON);'
        FROM sys.indexes AS i
        JOIN sys.tables AS t ON t.object_id = i.object_id
        WHERE t.schema_id = SCHEMA_ID(N'dwh')
          AND i.type IN (5, 6)   -- clustered / nonclustered columnstore
          AND EXISTS (
              SELECT 1 FROM sys.dm_db_column_store_row_group_physical_stats AS rg
              WHERE rg.object_id = i.object_id AND rg.index_id = i.index_id
                AND rg.state_desc IN (N'OPEN', N'CLOSED')
          );

    OPEN indexes;
    FETCH NEXT FROM indexes INTO @sql;
    WHILE @@FETCH_STATUS = 0
    BEGIN
        EXEC sys.sp_executesql @sql;
        FETCH NEXT FROM indexes INTO @sql;
    END;
    CLOSE indexes;
    DEALLOCATE indexes;
END;
GO
