SELECT m.measured_at, m.cell_id, c.region, m.data_gb, m.voice_minutes, m.active_users, m.load_pct
FROM silver.cell_counters m
JOIN silver.cells c ON c.cell_id = m.cell_id
