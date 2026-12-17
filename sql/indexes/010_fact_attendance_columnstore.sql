/*
    Analytic index of dwh.FactAttendance, chosen by measurement (docs/08_performance_report.md, ADR-016).
    Nonclustered columnstore on every column the report queries use; the rowstore clustered primary key stays
    for the ETL's lookups by grain. Rows inserted by a load land in delta rowgroups; the ETL compresses them
    at the end of every fact load (dwh.usp_maintain_columnstore).
    Other facts get no analytic index: each is below 1,000 pages and a scan is cheaper than maintaining one.
*/
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'NCCI_FactAttendance'
               AND object_id = OBJECT_ID(N'dwh.FactAttendance'))
    CREATE NONCLUSTERED COLUMNSTORE INDEX NCCI_FactAttendance
        ON dwh.FactAttendance (date_key, employee_id, department_key, position_key, location_key, contract_type_key,
                               regular_hours, overtime_hours);
GO
