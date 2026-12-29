SELECT customer_id, msisdn, account_ref, region, plan_code
FROM (
  SELECT *, row_number() OVER (PARTITION BY customer_id ORDER BY _source_file DESC, msisdn) AS rn
  FROM bronze.subscribers_raw
  WHERE customer_id IS NOT NULL AND customer_id <> ''
) t
WHERE rn = 1
