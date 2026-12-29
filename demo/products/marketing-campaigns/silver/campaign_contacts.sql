SELECT campaign_id, customer_id, msisdn, CAST(contacted AS BOOLEAN) AS contacted, CAST(converted AS BOOLEAN) AS converted
FROM bronze.campaign_contacts_raw
