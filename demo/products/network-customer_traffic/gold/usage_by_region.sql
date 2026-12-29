SELECT CAST(event_at AS DATE) AS day, region, service_type, count(DISTINCT customer_id) AS customers,
       CAST(sum(duration_sec) AS BIGINT) AS duration_sec, CAST(sum(data_mb) AS DECIMAL(18,2)) AS data_mb
FROM silver.usage_events
GROUP BY CAST(event_at AS DATE), region, service_type
