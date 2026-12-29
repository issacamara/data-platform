SELECT charge_id, customer_id, CAST(charge_date AS DATE) AS charge_date, CAST(amount AS DECIMAL(10,2)) AS amount
FROM (
  SELECT *, row_number() OVER (PARTITION BY charge_id ORDER BY _source_file DESC, charge_date, customer_id) AS rn
  FROM bronze.charges_raw
  WHERE charge_id IS NOT NULL AND charge_id <> ''
) t
WHERE rn = 1
