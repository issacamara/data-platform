WITH reach AS (
  SELECT campaign_id, count(CASE WHEN contacted THEN 1 END) AS contacted, count(CASE WHEN converted THEN 1 END) AS converted
  FROM silver.campaign_contacts
  GROUP BY campaign_id
)
SELECT r.campaign_id, r.contacted, r.converted,
       CAST(r.converted / nullif(r.contacted, 0) AS DECIMAL(5,4)) AS conversion_rate,
       CAST(c.budget_amount / nullif(r.converted, 0) AS DECIMAL(12,2)) AS cost_per_conversion
FROM reach r
JOIN silver.campaigns c ON c.campaign_id = r.campaign_id
