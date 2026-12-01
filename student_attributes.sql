-- {pidm_binds} is replaced only with generated bind names, never input values.
SELECT a.sgrsatt_pidm AS pidm, a.sgrsatt_term_code_eff AS effective_term,
       a.sgrsatt_atts_code AS attribute_code
FROM SATURN.SGRSATT a
WHERE (a.sgrsatt_vpdi_code = :vpdi OR a.sgrsatt_vpdi_code IS NULL)
  AND a.sgrsatt_pidm IN ({pidm_binds})
