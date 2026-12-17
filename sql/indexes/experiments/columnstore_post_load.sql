/*
    After a load, rows inserted into a table with a nonclustered columnstore index sit in delta rowgroups
    (rowstore) until the background tuple mover compresses them. Compress them now, so the measurement reads the
    columnstore and the ETL cost of this maintenance is measured too.
*/
ALTER INDEX NCCI_FactAttendance ON dwh.FactAttendance REORGANIZE WITH (COMPRESS_ALL_ROW_GROUPS = ON);
GO
