SELECT cell_id, site_name, region, technology, CAST(latitude AS DECIMAL(9,6)) AS latitude,
       CAST(longitude AS DECIMAL(9,6)) AS longitude, CAST(capacity_mbps AS BIGINT) AS capacity_mbps
FROM (
  SELECT *, row_number() OVER (PARTITION BY cell_id ORDER BY _source_file DESC, site_name) AS rn
  FROM bronze.cells_raw
  WHERE cell_id IS NOT NULL AND cell_id <> ''
) t
WHERE rn = 1
