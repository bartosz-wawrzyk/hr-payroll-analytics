-- Overtime & Workload, department drill-through: one department over the whole history.
-- The clustered key starts with the date, so a department filter cannot use it.
SELECT d.[year], d.[month], SUM(f.overtime_hours) AS overtime_hours, COUNT(DISTINCT f.employee_id) AS employees
FROM dwh.FactAttendance AS f
JOIN dwh.DimDate AS d ON d.date_key = f.date_key
JOIN dwh.DimDepartment AS dep ON dep.department_key = f.department_key
WHERE dep.department_code = 'PRD'
GROUP BY d.[year], d.[month]
ORDER BY d.[year], d.[month];
