-- Workforce Analytics: headcount and FTE at month end, average FTE, per department and month (all history).
SELECT f.month_key, dep.department_name,
       SUM(CAST(f.is_active_eom AS INT)) AS headcount, SUM(f.fte_eom) AS fte, SUM(f.avg_fte) AS avg_fte,
       SUM(CAST(f.is_hire AS INT)) AS hires, SUM(CAST(f.is_termination AS INT)) AS terminations
FROM dwh.FactEmployment AS f
JOIN dwh.DimDepartment AS dep ON dep.department_key = f.department_key
GROUP BY f.month_key, dep.department_name
ORDER BY f.month_key, dep.department_name;
