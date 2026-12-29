WITH events AS (
  SELECT *, CAST(event_at AS DATE) AS day,
         row_number() OVER (PARTITION BY CAST(event_at AS DATE), customer_id, service_type ORDER BY event_at DESC, event_id DESC) AS latest
  FROM silver.usage_events
)
SELECT day, customer_id, max(msisdn) AS msisdn, max(imsi) AS imsi, service_type,
       max(CASE WHEN latest = 1 THEN cell_id END) AS last_cell_id, count(*) AS events,
       CAST(sum(duration_sec) AS BIGINT) AS duration_sec, CAST(sum(data_mb) AS DECIMAL(18,2)) AS data_mb
FROM events
GROUP BY day, customer_id, service_type
