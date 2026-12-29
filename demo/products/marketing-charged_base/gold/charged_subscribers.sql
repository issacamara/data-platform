-- In the charged base on a day: at least one charge above zero in the 30 days up to it.
WITH days AS (SELECT DISTINCT charge_date AS day FROM silver.charges ORDER BY day DESC LIMIT 7)
SELECT d.day, s.customer_id, s.msisdn, s.account_ref, s.region, s.plan_code,
       count(*) AS charges_30d, CAST(sum(c.amount) AS DECIMAL(18,2)) AS amount_30d
FROM days d
JOIN silver.charges c ON c.amount > 0 AND c.charge_date BETWEEN date_sub(d.day, 29) AND d.day
JOIN silver.subscribers s ON s.customer_id = c.customer_id
GROUP BY d.day, s.customer_id, s.msisdn, s.account_ref, s.region, s.plan_code
