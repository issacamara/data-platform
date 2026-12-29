-- No row is dropped for a duplicate id: the uniqueness rule must be able to block.
SELECT topup_id, CAST(topup_at AS TIMESTAMP) AS topup_at, customer_id, msisdn, payment_ref, channel, region,
       CAST(amount AS DECIMAL(10,2)) AS amount, currency
FROM bronze.topups_raw
