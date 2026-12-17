-- Absence Analytics: absence days and hours by type and location in one year.
SELECT l.city, t.absence_type_name, t.is_planned,
       SUM(f.absence_days) AS absence_days, SUM(f.absence_hours) AS absence_hours, COUNT(*) AS event_months
FROM dwh.FactAbsence AS f
JOIN dwh.DimDate AS d ON d.date_key = f.month_key
JOIN dwh.DimLocation AS l ON l.location_key = f.location_key
JOIN dwh.DimAbsenceType AS t ON t.absence_type_key = f.absence_type_key
WHERE d.[year] = 2025
GROUP BY l.city, t.absence_type_name, t.is_planned
ORDER BY l.city, t.absence_type_name;
