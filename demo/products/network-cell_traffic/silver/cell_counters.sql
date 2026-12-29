SELECT CAST(measured_at AS TIMESTAMP) AS measured_at, cell_id, CAST(data_gb AS DECIMAL(12,2)) AS data_gb,
       CAST(voice_minutes AS DECIMAL(12,2)) AS voice_minutes, CAST(active_users AS BIGINT) AS active_users,
       CAST(load_pct AS DECIMAL(5,2)) AS load_pct
FROM bronze.cell_counters_raw
