SELECT CAST(topup_at AS DATE) AS day, channel, count(*) AS topups, count(DISTINCT customer_id) AS customers,
       CAST(sum(amount) AS DECIMAL(18,2)) AS total_amount, CAST(avg(amount) AS DECIMAL(18,2)) AS average_amount
FROM silver.topups
GROUP BY CAST(topup_at AS DATE), channel
