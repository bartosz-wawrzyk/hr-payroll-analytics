-- Employee drill-through: the daily attendance history of one employee.
SELECT d.[date], f.regular_hours, f.overtime_hours, dep.department_code
FROM dwh.FactAttendance AS f
JOIN dwh.DimDate AS d ON d.date_key = f.date_key
JOIN dwh.DimDepartment AS dep ON dep.department_key = f.department_key
WHERE f.employee_id = 'E00001'
ORDER BY d.[date];
