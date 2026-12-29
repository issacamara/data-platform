WITH latest AS (SELECT max(CAST(topup_at AS DATE)) AS day FROM silver.topups),
recent AS (
  SELECT t.customer_id, t.msisdn, t.channel, t.amount, CAST(t.topup_at AS DATE) AS day
  FROM silver.topups t CROSS JOIN latest l
  WHERE CAST(t.topup_at AS DATE) > date_sub(l.day, 30)
),
channels AS (
  SELECT customer_id, channel, row_number() OVER (PARTITION BY customer_id ORDER BY count(*) DESC, channel) AS rn
  FROM recent
  GROUP BY customer_id, channel
)
SELECT r.customer_id, max(r.msisdn) AS msisdn, count(*) AS topups_30d, CAST(sum(r.amount) AS DECIMAL(18,2)) AS amount_30d,
       CAST(datediff(l.day, max(r.day)) AS BIGINT) AS days_since_last, c.channel AS preferred_channel
FROM recent r
CROSS JOIN latest l
JOIN channels c ON c.customer_id = r.customer_id AND c.rn = 1
GROUP BY r.customer_id, l.day, c.channel
