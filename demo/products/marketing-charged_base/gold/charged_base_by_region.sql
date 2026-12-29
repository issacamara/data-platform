-- The same definition as charged_subscribers, from silver: gold tables are built in no set order.
WITH days AS (SELECT DISTINCT charge_date AS day FROM silver.charges ORDER BY day DESC LIMIT 7),
charged AS (
  SELECT d.day, s.region, s.customer_id, sum(c.amount) AS amount
  FROM days d
  JOIN silver.charges c ON c.amount > 0 AND c.charge_date BETWEEN date_sub(d.day, 29) AND d.day
  JOIN silver.subscribers s ON s.customer_id = c.customer_id
  GROUP BY d.day, s.region, s.customer_id
),
regions AS (SELECT region, count(*) AS total FROM silver.subscribers GROUP BY region)
SELECT d.day, r.region, count(c.customer_id) AS charged_subscribers, r.total AS total_subscribers,
       CAST(count(c.customer_id) / r.total AS DECIMAL(5,4)) AS charged_ratio,
       CAST(coalesce(sum(c.amount), 0) AS DECIMAL(18,2)) AS amount_30d
FROM days d
CROSS JOIN regions r
LEFT JOIN charged c ON c.day = d.day AND c.region = r.region
GROUP BY d.day, r.region, r.total
