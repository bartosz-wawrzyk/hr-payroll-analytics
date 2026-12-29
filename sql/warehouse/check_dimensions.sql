/*
    Integrity checks of the dimensions (stage 3.2). Read-only. From the repository root:
        docker cp sql/warehouse/check_dimensions.sql hr-payroll-sqlserver:/tmp/check_dimensions.sql
        docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_dimensions.sql
    The first result lists every check with failures = 0 when the warehouse is consistent; the second the volumes.
    Also executed by tests/test_dimensions_integration.py.
*/

EXEC dwh.usp_check_dimensions;   -- sql/procedures/300_checks.sql

-- Volumes (compare with the source files)
SELECT N'DimDate' AS dimension, COUNT(*) AS members FROM dwh.DimDate
UNION ALL SELECT N'DimLocation',     COUNT(*) FROM dwh.DimLocation     WHERE location_key <> -1
UNION ALL SELECT N'DimDepartment',   COUNT(*) FROM dwh.DimDepartment   WHERE department_key <> -1
UNION ALL SELECT N'DimPosition',     COUNT(*) FROM dwh.DimPosition     WHERE position_key <> -1
UNION ALL SELECT N'DimContractType', COUNT(*) FROM dwh.DimContractType WHERE contract_type_key <> -1
UNION ALL SELECT N'DimAbsenceType',  COUNT(*) FROM dwh.DimAbsenceType  WHERE absence_type_key <> -1
UNION ALL SELECT N'DimEmployee (versions)', COUNT(*) FROM dwh.DimEmployee WHERE employee_key <> -1
UNION ALL SELECT N'DimEmployee (employees)', COUNT(DISTINCT employee_id) FROM dwh.DimEmployee WHERE employee_key <> -1;
