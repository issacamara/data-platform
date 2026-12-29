SELECT event_id, customer_id, msisdn, imsi, region, service_type, cell_id, CAST(event_at AS TIMESTAMP) AS event_at,
       CAST(duration_sec AS BIGINT) AS duration_sec, CAST(data_mb AS DECIMAL(12,2)) AS data_mb
FROM bronze.usage_events_raw
