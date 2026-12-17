/*
    Experiment "columnstore": one nonclustered columnstore index on dwh.FactAttendance with every column the
    report queries use. Column-wise compression and batch mode target the aggregations (q02, q03); the rowstore
    clustered primary key stays for the ETL's lookups by grain. Adopted as sql/indexes/010_fact_attendance_columnstore.sql;
    the warehouse load compresses its delta rowgroups (dwh.usp_maintain_columnstore).
*/
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'NCCI_FactAttendance'
               AND object_id = OBJECT_ID(N'dwh.FactAttendance'))
    CREATE NONCLUSTERED COLUMNSTORE INDEX NCCI_FactAttendance
        ON dwh.FactAttendance (date_key, employee_id, department_key, position_key, location_key, contract_type_key,
                               regular_hours, overtime_hours);
GO
