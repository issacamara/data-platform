SELECT campaign_id, campaign_name, channel, CAST(start_date AS DATE) AS start_date, CAST(end_date AS DATE) AS end_date,
       budget_code, CAST(budget_amount AS DECIMAL(12,2)) AS budget_amount
FROM (
  SELECT *, row_number() OVER (PARTITION BY campaign_id ORDER BY _source_file DESC, campaign_name) AS rn
  FROM bronze.campaigns_raw
  WHERE campaign_id IS NOT NULL AND campaign_id <> ''
) t
WHERE rn = 1
