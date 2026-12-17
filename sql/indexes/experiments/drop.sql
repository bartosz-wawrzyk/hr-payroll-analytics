-- Removes every experiment index (used by the integration test between variants).
DROP INDEX IF EXISTS IX_FactAttendance_employee ON dwh.FactAttendance;
DROP INDEX IF EXISTS IX_FactAttendance_department ON dwh.FactAttendance;
DROP INDEX IF EXISTS NCCI_FactAttendance ON dwh.FactAttendance;
GO
