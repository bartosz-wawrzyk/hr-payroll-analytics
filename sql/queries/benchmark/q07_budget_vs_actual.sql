-- Budget vs Actual (rules B2, B4): planned and actual cost per department x location x month in one year.
-- Actual cost without a budget row is kept (FULL JOIN) and shown as unbudgeted.
WITH actual AS (
    SELECT f.month_key, f.department_key, f.location_key, SUM(f.total_cost) AS actual_cost
    FROM dwh.FactPayroll AS f
    JOIN dwh.DimDate AS d ON d.date_key = f.month_key
    WHERE d.[year] = 2025
    GROUP BY f.month_key, f.department_key, f.location_key
),
budget_plan AS (
    SELECT b.month_key, b.department_key, b.location_key, b.planned_cost
    FROM dwh.FactBudget AS b
    JOIN dwh.DimDate AS d ON d.date_key = b.month_key
    WHERE d.[year] = 2025
)
SELECT COALESCE(a.month_key, p.month_key) AS month_key,
       dep.department_code, l.city,
       p.planned_cost, a.actual_cost,
       a.actual_cost - p.planned_cost AS variance,
       CASE WHEN p.planned_cost IS NULL THEN a.actual_cost END AS unbudgeted_cost
FROM actual AS a
FULL JOIN budget_plan AS p
    ON p.month_key = a.month_key AND p.department_key = a.department_key AND p.location_key = a.location_key
JOIN dwh.DimDepartment AS dep ON dep.department_key = COALESCE(a.department_key, p.department_key)
JOIN dwh.DimLocation AS l ON l.location_key = COALESCE(a.location_key, p.location_key)
ORDER BY month_key, dep.department_code, l.city;
