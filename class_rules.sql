SELECT r.sgrclsr_seq_no AS rule_id, r.sgrclsr_levl_code AS levl,
       r.sgrclsr_clas_code AS class_code, r.sgrclsr_from_hours AS from_hours,
       r.sgrclsr_to_hours AS to_hours, a.sgrcatt_atts_code AS attribute_code
FROM SATURN.SGRCLSR r
LEFT JOIN SATURN.SGRCATT a ON a.sgrcatt_seq_no = r.sgrclsr_seq_no
 AND (a.sgrcatt_vpdi_code = :vpdi OR a.sgrcatt_vpdi_code IS NULL)
WHERE r.sgrclsr_vpdi_code = :vpdi OR r.sgrclsr_vpdi_code IS NULL
