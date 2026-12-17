/*
    Integrity checks of the dimensions (stage 3.2). Read-only. From the repository root:
        docker cp sql/warehouse/check_dimensions.sql hr-payroll-sqlserver:/tmp/check_dimensions.sql
        docker exec -it hr-payroll-sqlserver /opt/mssql-tools18/bin/sqlcmd -C -I -S localhost -U sa -d HRPayrollDW -i /tmp/check_dimensions.sql
    The first result lists every check with failures = 0 when the warehouse is consistent; the second the volumes.
    Also executed by tests/test_dimensions_integration.py.
*/

SELECT check_name, failures
FROM (
    -- SCD2: every employee has exactly one current version
    SELECT N'one current version per employee' AS check_name, COUNT(*) AS failures
    FROM (SELECT employee_id FROM dwh.DimEmployee WHERE employee_key <> -1
          GROUP BY employee_id HAVING SUM(CAST(is_current AS INT)) <> 1) x
    UNION ALL
    -- SCD2: the current version is the latest one
    SELECT N'current version is the latest', COUNT(*)
    FROM dwh.DimEmployee e
    WHERE e.is_current = 1 AND e.employee_key <> -1
      AND EXISTS (SELECT 1 FROM dwh.DimEmployee n WHERE n.employee_id = e.employee_id AND n.valid_from > e.valid_from)
    UNION ALL
    -- SCD2: no gaps and no overlaps between consecutive versions
    SELECT N'contiguous versions', COUNT(*)
    FROM (SELECT valid_from, LAG(valid_to) OVER (PARTITION BY employee_id ORDER BY valid_from) AS prev_to
          FROM dwh.DimEmployee WHERE employee_key <> -1) x
    WHERE prev_to IS NOT NULL AND DATEDIFF(DAY, prev_to, valid_from) <> 1
    UNION ALL
    -- SCD2: version numbers are 1..n without holes
    SELECT N'version numbers 1..n', COUNT(*)
    FROM (SELECT version_number, ROW_NUMBER() OVER (PARTITION BY employee_id ORDER BY valid_from) AS expected
          FROM dwh.DimEmployee WHERE employee_key <> -1) x
    WHERE version_number <> expected
    UNION ALL
    -- Only the last version may be open
    SELECT N'only the last version is open', COUNT(*)
    FROM dwh.DimEmployee WHERE valid_to = '9999-12-31' AND is_current = 0
    UNION ALL
    -- A terminated employee has no open version and the last version ends on the termination date
    SELECT N'last version ends on termination date', COUNT(*)
    FROM dwh.DimEmployee
    WHERE is_current = 1 AND termination_date IS NOT NULL AND valid_to <> termination_date
    UNION ALL
    -- Dimension loads never map to the unknown member
    SELECT N'no employee version on unknown members', COUNT(*)
    FROM dwh.DimEmployee
    WHERE employee_key <> -1 AND -1 IN (department_key, position_key, location_key, contract_type_key)
    UNION ALL
    -- DimDate covers whole years without holes
    SELECT N'DimDate contiguous whole years',
           CASE WHEN COUNT(*) = DATEDIFF(DAY, MIN([date]), MAX([date])) + 1
                 AND DATEPART(DAYOFYEAR, MIN([date])) = 1 AND MONTH(MAX([date])) = 12 AND DAY(MAX([date])) = 31
                THEN 0 ELSE 1 END
    FROM dwh.DimDate
) checks;

-- Volumes (compare with the source files)
SELECT N'DimDate' AS dimension, COUNT(*) AS members FROM dwh.DimDate
UNION ALL SELECT N'DimLocation',     COUNT(*) FROM dwh.DimLocation     WHERE location_key <> -1
UNION ALL SELECT N'DimDepartment',   COUNT(*) FROM dwh.DimDepartment   WHERE department_key <> -1
UNION ALL SELECT N'DimPosition',     COUNT(*) FROM dwh.DimPosition     WHERE position_key <> -1
UNION ALL SELECT N'DimContractType', COUNT(*) FROM dwh.DimContractType WHERE contract_type_key <> -1
UNION ALL SELECT N'DimAbsenceType',  COUNT(*) FROM dwh.DimAbsenceType  WHERE absence_type_key <> -1
UNION ALL SELECT N'DimEmployee (versions)', COUNT(*) FROM dwh.DimEmployee WHERE employee_key <> -1
UNION ALL SELECT N'DimEmployee (employees)', COUNT(DISTINCT employee_id) FROM dwh.DimEmployee WHERE employee_key <> -1;
