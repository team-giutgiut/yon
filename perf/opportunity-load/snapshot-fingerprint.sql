SET default_transaction_read_only = on;
SET search_path TO application, pg_catalog;

SELECT 'users' AS t, count(*) AS n,
       md5(string_agg(concat_ws('|', id, kakao_id), '#' ORDER BY id)) AS h
FROM users WHERE kakao_id BETWEEN 9100000001 AND 9100000099
UNION ALL
SELECT 'eligibility_profiles', count(*),
       md5(string_agg(concat_ws('|', p.user_id, p.profile_version), '#' ORDER BY p.user_id))
FROM eligibility_profiles p JOIN users u ON u.id = p.user_id
WHERE u.kakao_id BETWEEN 9100000001 AND 9100000099
UNION ALL
SELECT 'eligibility_set_results', count(*),
       md5(string_agg(concat_ws('|', r.user_id, r.condition_set_id, r.profile_version,
                                r.rule_version, r.eligibility_status, r.valid_until), '#'
                      ORDER BY r.user_id, r.condition_set_id))
FROM eligibility_set_results r JOIN users u ON u.id = r.user_id
WHERE u.kakao_id BETWEEN 9100000001 AND 9100000099
UNION ALL
SELECT 'user_interests', count(*),
       md5(string_agg(concat_ws('|', i.user_id, i.interest_type, i.interest_code), '#'
                      ORDER BY i.user_id, i.interest_type, i.interest_code))
FROM user_interests i JOIN users u ON u.id = i.user_id
WHERE u.kakao_id BETWEEN 9100000001 AND 9100000099
UNION ALL
SELECT 'user_opportunity_preferences', count(*),
       md5(string_agg(concat_ws('|', p.user_id, p.opportunity_id, p.is_saved, p.is_hidden), '#'
                      ORDER BY p.user_id, p.opportunity_id))
FROM user_opportunity_preferences p JOIN users u ON u.id = p.user_id
WHERE u.kakao_id BETWEEN 9100000001 AND 9100000099
ORDER BY 1;

SELECT 'opportunity_categories' AS t, count(*) AS n,
       md5(string_agg(c::text, '|' ORDER BY id)) AS h
FROM opportunity_categories c;
