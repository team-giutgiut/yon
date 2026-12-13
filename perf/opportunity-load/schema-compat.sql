-- Dedicated snapshot copy only. The source dump and existing databases are untouched.
BEGIN;
CREATE TABLE application.kakao_unlink_tasks (
    kakao_id bigint PRIMARY KEY,
    status varchar(16) NOT NULL,
    attempt_count integer NOT NULL,
    next_attempt_at timestamp(6) with time zone NOT NULL,
    created_at timestamp(6) with time zone NOT NULL,
    completed_at timestamp(6) with time zone,
    last_error varchar(80)
);
CREATE INDEX idx_kakao_unlink_retry ON application.kakao_unlink_tasks (status, next_attempt_at);
GRANT SELECT ON application.kakao_unlink_tasks TO application_user;
COMMIT;
