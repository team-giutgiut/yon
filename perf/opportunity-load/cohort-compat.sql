-- Dedicated DB copy only: retain the rare-interest S3 case as the snapshot ages.
-- Never update normalized opportunities or the original dump.
BEGIN;
DO $$
DECLARE
    s3_id bigint;
    candidate_count integer;
BEGIN
    SELECT id INTO STRICT s3_id FROM application.users WHERE kakao_id = 9100000003;
    IF (SELECT count(*) FROM application.user_interests
        WHERE user_id = s3_id AND interest_type = 'DETAIL_CATEGORY'
          AND interest_code = '항공기제작') <> 1 THEN
        RAISE EXCEPTION 'S3 source interest differs from snapshot';
    END IF;
    SELECT count(*) INTO candidate_count
    FROM application.eligibility_set_results r
    JOIN application.eligibility_profiles p ON p.user_id = r.user_id
    JOIN application.opportunity_versions v ON v.condition_set_id = r.condition_set_id
    JOIN application.opportunities o ON o.current_version_id = v.id
    JOIN application.training_course_details d ON d.version_id = v.id
    WHERE r.user_id = s3_id AND r.profile_version = p.profile_version
      AND r.rule_version = '4' AND (r.valid_until IS NULL OR r.valid_until > CURRENT_DATE)
      AND r.eligibility_status IN ('ELIGIBLE', 'POSSIBLY_ELIGIBLE')
      AND v.personalization_status IN ('PERSONALIZABLE', 'UNKNOWN')
      AND o.opportunity_type = 'VOCATIONAL_TRAINING'
      AND o.detail_category = '에너지·자원'
      AND d.training_start_date >= CURRENT_DATE + 7
      AND NOT EXISTS (SELECT 1 FROM application.user_opportunity_preferences h
                      WHERE h.user_id = s3_id AND h.opportunity_id = o.id AND h.is_hidden = true);
    IF candidate_count < 1 OR candidate_count > 50 THEN
        RAISE EXCEPTION 'Rare-interest candidate count outside 1..50: %', candidate_count;
    END IF;
    UPDATE application.user_interests SET interest_code = '에너지·자원'
    WHERE user_id = s3_id AND interest_type = 'DETAIL_CATEGORY'
      AND interest_code = '항공기제작';
END $$;
COMMIT;
