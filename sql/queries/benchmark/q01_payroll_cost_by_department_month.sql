-- Payroll Analytics: monthly cost per department in one year (line chart + matrix).
-- Filter through the date dimension, as Power BI does.
SELECT d.[year], d.[month], dep.department_name,
       SUM(f.gross_total) AS gross, SUM(f.employer_cost) AS employer_cost, SUM(f.total_cost) AS total_cost,
       COUNT(*) AS paid_employees
FROM dwh.FactPayroll AS f
JOIN dwh.DimDate AS d ON d.date_key = f.month_key
JOIN dwh.DimDepartment AS dep ON dep.department_key = f.department_key
WHERE d.[year] = 2025
GROUP BY d.[year], d.[month], dep.department_name
ORDER BY d.[month], dep.department_name;
