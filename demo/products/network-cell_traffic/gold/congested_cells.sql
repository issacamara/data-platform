SELECT CAST(m.measured_at AS DATE) AS day, m.cell_id, c.region, CAST(max(m.load_pct) AS DECIMAL(5,2)) AS peak_load_pct,
       count(CASE WHEN m.load_pct > 80 THEN 1 END) AS hours_above_80
FROM silver.cell_counters m
JOIN silver.cells c ON c.cell_id = m.cell_id
GROUP BY CAST(m.measured_at AS DATE), m.cell_id, c.region
HAVING max(m.load_pct) > 80
