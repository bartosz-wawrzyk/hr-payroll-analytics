-- Overtime & Workload: hours and overtime rate per location and month in one year (~250k attendance rows).
SELECT d.[year], d.[month], l.city,
       SUM(f.regular_hours) AS regular_hours, SUM(f.overtime_hours) AS overtime_hours,
       CAST(SUM(f.overtime_hours) * 100.0 / NULLIF(SUM(f.regular_hours + f.overtime_hours), 0) AS DECIMAL(5, 2))
           AS overtime_rate_pct
FROM dwh.FactAttendance AS f
JOIN dwh.DimDate AS d ON d.date_key = f.date_key
JOIN dwh.DimLocation AS l ON l.location_key = f.location_key
WHERE d.[year] = 2025
GROUP BY d.[year], d.[month], l.city
ORDER BY d.[month], l.city;
