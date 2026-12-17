/*
    Experiment "btree": two targeted rowstore indexes on dwh.FactAttendance, the only fact large enough to matter
    (1M rows, 81 MB; all other facts are below 1,000 pages and are scanned faster than any seek plan pays off).
    Baseline problems they target:
      q04 employee drill-through: 5,612 reads for 1,085 rows (one clustered seek per calendar day),
      q03 one department over all years: 10,651 reads = the whole table.
    Covering (INCLUDE) so the queries never return to the clustered index.
*/
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_FactAttendance_employee'
               AND object_id = OBJECT_ID(N'dwh.FactAttendance'))
    CREATE NONCLUSTERED INDEX IX_FactAttendance_employee
        ON dwh.FactAttendance (employee_id, date_key)
        INCLUDE (department_key, regular_hours, overtime_hours);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_FactAttendance_department'
               AND object_id = OBJECT_ID(N'dwh.FactAttendance'))
    CREATE NONCLUSTERED INDEX IX_FactAttendance_department
        ON dwh.FactAttendance (department_key, date_key)
        INCLUDE (employee_id, overtime_hours);
GO
