-- Oracle 19c SELECT only. Run against ONESIS, not the integration query layer.
-- Binds: :vpdi, :as_of (Oracle DATE).
-- Contact/effective-record rules are candidates; see README.md.
-- Returns source fields; Python writes the ordered 43-field file.
WITH terms AS (
    SELECT DISTINCT SUBSTR(srbricc_acad_prog_name,
        INSTR(srbricc_acad_prog_name, ':') + 1) AS term_code
    FROM SATURN.SRBRICC
    WHERE srbricc_vpdi_code = :vpdi
      AND srbricc_program IS NULL AND srbricc_levl_code = '00'
      AND SUBSTR(srbricc_acad_prog_name, 1,
          INSTR(srbricc_acad_prog_name, ':') - 1) = 'MEDICAT_TERM'
), eligible AS (
    SELECT DISTINCT e.sfbetrm_pidm AS pidm, e.sfbetrm_term_code AS term_code
    FROM SATURN.SFBETRM e
    JOIN terms t ON t.term_code = e.sfbetrm_term_code
    WHERE e.sfbetrm_vpdi_code = :vpdi
      AND EXISTS (
          SELECT 1 FROM SATURN.STVESTS es
          WHERE es.stvests_code = e.sfbetrm_ests_code
            AND es.stvests_eff_headcount = 'Y')
      AND EXISTS (
          SELECT 1 FROM SATURN.SFRSTCR reg
          JOIN SATURN.STVRSTS rs ON rs.stvrsts_code = reg.sfrstcr_rsts_code
          WHERE reg.sfrstcr_pidm = e.sfbetrm_pidm
            AND reg.sfrstcr_term_code = e.sfbetrm_term_code
            AND reg.sfrstcr_vpdi_code = :vpdi
            AND rs.stvrsts_incl_sect_enrl = 'Y')
), student_terms AS (
    -- Compute effective terms before the outer join (avoids ORA-01799).
    SELECT e.pidm, e.term_code,
           MAX(s.sgbstdn_term_code_eff) AS effective_term
    FROM eligible e
    JOIN SATURN.SGBSTDN s ON s.sgbstdn_pidm = e.pidm
         AND s.sgbstdn_vpdi_code = :vpdi
         AND s.sgbstdn_term_code_eff <= e.term_code
    GROUP BY e.pidm, e.term_code
), people AS (
    SELECT DISTINCT pidm FROM eligible
), rules AS (
    SELECT gtvsdax_internal_code AS rule_name,
           gtvsdax_external_code AS atyp,
           MIN(gtvsdax_internal_code_seqno) AS priority
    FROM GENERAL.GTVSDAX
    WHERE gtvsdax_vpdi_code = :vpdi
      AND gtvsdax_internal_code IN ('ENRLADDR', 'STDNADDR')
      AND gtvsdax_internal_code_group = 'ADDRESS'
    GROUP BY gtvsdax_internal_code, gtvsdax_external_code
), address_by_type AS (
    SELECT a.*, ROW_NUMBER() OVER (
        PARTITION BY a.spraddr_pidm, a.spraddr_atyp_code
        ORDER BY a.spraddr_from_date DESC NULLS LAST,
                 a.spraddr_seqno DESC NULLS LAST,
                 a.spraddr_surrogate_id DESC NULLS LAST) AS type_rank
    FROM SATURN.SPRADDR a
    JOIN people p ON p.pidm = a.spraddr_pidm
    WHERE TRIM(a.spraddr_status_ind) IS NULL
      AND (a.spraddr_from_date IS NULL OR a.spraddr_from_date <= :as_of)
      AND (a.spraddr_to_date IS NULL OR a.spraddr_to_date >= :as_of)
), addresses AS (
    SELECT a.*, rules.rule_name, rules.priority,
           ROW_NUMBER() OVER (
               PARTITION BY a.spraddr_pidm, rules.rule_name
               ORDER BY rules.priority, a.spraddr_atyp_code) AS slot
    FROM address_by_type a
    JOIN rules ON rules.atyp = a.spraddr_atyp_code
    WHERE a.type_rank = 1
), phones AS (
    SELECT t.*, ROW_NUMBER() OVER (
        PARTITION BY t.sprtele_pidm, t.sprtele_atyp_code, t.sprtele_addr_seqno
        ORDER BY t.sprtele_seqno DESC NULLS LAST,
                 t.sprtele_surrogate_id DESC NULLS LAST) AS phone_rank
    FROM SATURN.SPRTELE t
    JOIN people p ON p.pidm = t.sprtele_pidm
    WHERE TRIM(t.sprtele_status_ind) IS NULL
      AND t.sprtele_primary_ind = 'Y'
), emails AS (
    SELECT m.*, ROW_NUMBER() OVER (
        PARTITION BY m.goremal_pidm
        ORDER BY CASE WHEN m.goremal_preferred_ind = 'Y' THEN 0 ELSE 1 END,
                 CASE WHEN m.goremal_emal_code = 'EMP' THEN 0 ELSE 1 END,
                 m.goremal_activity_date DESC NULLS LAST,
                 m.goremal_surrogate_id DESC NULLS LAST) AS email_rank
    FROM GENERAL.GOREMAL m
    JOIN people p ON p.pidm = m.goremal_pidm
    WHERE m.goremal_vpdi_code = :vpdi
      AND m.goremal_status_ind = 'A'
      AND m.goremal_emal_code IN ('EMP', 'UNIV')
      AND TRIM(m.goremal_email_address) IS NOT NULL
)
SELECT e.pidm, e.term_code, i.spriden_id AS student_id,
       i.spriden_last_name AS last_name, i.spriden_first_name AS first_name,
       SUBSTR(i.spriden_mi, 1, 1) AS middle_initial,
       b.spbpers_pidm AS bio_pidm, b.spbpers_sex AS sex,
       b.spbpers_birth_date AS birth_date,
       s.sgbstdn_pidm AS student_pidm, s.sgbstdn_levl_code AS levl,
       s.sgbstdn_term_code_admit AS admit_term,
       s.sgbstdn_full_part_ind AS full_part,
       REPLACE(a.spraddr_street_line1, ',', ' ') AS street,
       a.spraddr_city AS city, a.spraddr_stat_code AS state,
       a.spraddr_zip AS zip,
       h.sprtele_phone_area || h.sprtele_phone_number AS home_phone,
       c.sprtele_phone_area || c.sprtele_phone_number AS second_phone,
       TRIM(m.goremal_email_address) AS email,
       s.sgbstdn_term_code_eff AS effective_term,
       (SELECT NVL(SUM(g.shrtGPA_hours_earned), 0)
        FROM SATURN.SHRTGPA g
        WHERE g.shrtgpa_pidm = e.pidm AND g.shrtgpa_levl_code = s.sgbstdn_levl_code
          AND g.shrtgpa_term_code <= e.term_code
          AND g.shrtgpa_gpa_type_ind IN ('I','T')
          AND (g.shrtgpa_vpdi_code = :vpdi OR g.shrtgpa_vpdi_code IS NULL)
       ) AS earned_hours
FROM eligible e
LEFT JOIN SATURN.SPRIDEN i ON i.spriden_pidm = e.pidm
     AND i.spriden_change_ind IS NULL AND i.spriden_entity_ind = 'P'
LEFT JOIN SATURN.SPBPERS b ON b.spbpers_pidm = e.pidm
LEFT JOIN student_terms st ON st.pidm = e.pidm AND st.term_code = e.term_code
LEFT JOIN SATURN.SGBSTDN s ON s.sgbstdn_pidm = e.pidm
     AND s.sgbstdn_vpdi_code = :vpdi
     AND s.sgbstdn_term_code_eff = st.effective_term
LEFT JOIN addresses a ON a.spraddr_pidm = e.pidm
     AND a.rule_name = 'ENRLADDR' AND a.slot = 1
LEFT JOIN addresses ha ON ha.spraddr_pidm = e.pidm
     AND ha.rule_name = 'STDNADDR' AND ha.slot = 1
LEFT JOIN addresses ca ON ca.spraddr_pidm = e.pidm
     AND ca.rule_name = 'STDNADDR' AND ca.slot = 2
LEFT JOIN phones h ON h.sprtele_pidm = e.pidm
     AND h.sprtele_atyp_code = ha.spraddr_atyp_code
     AND h.sprtele_addr_seqno = ha.spraddr_seqno AND h.phone_rank = 1
LEFT JOIN phones c ON c.sprtele_pidm = e.pidm
     AND c.sprtele_atyp_code = ca.spraddr_atyp_code
     AND c.sprtele_addr_seqno = ca.spraddr_seqno AND c.phone_rank = 1
LEFT JOIN emails m ON m.goremal_pidm = e.pidm AND m.email_rank = 1
WHERE b.spbpers_dead_ind IS NULL
ORDER BY i.spriden_id, e.term_code
