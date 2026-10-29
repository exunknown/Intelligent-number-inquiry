SET NAMES utf8mb4;
USE meta;

SET @insight_report_policy_version = COALESCE(
    (SELECT version FROM authz_policy_version WHERE id = 1),
    0
) + 1;

INSERT IGNORE INTO authz_policy
    (id, subject, resource, action, effect, version, active, created_by, created_at)
VALUES
    ('00000000-0000-4000-8000-000000000016', 'role:analyst', 'api:insight-report', 'execute', 'allow', @insight_report_policy_version, TRUE, 'bootstrap', UTC_TIMESTAMP(6)),
    ('00000000-0000-4000-8000-000000000017', 'role:platform_admin', 'api:insight-report', 'execute', 'allow', @insight_report_policy_version, TRUE, 'bootstrap', UTC_TIMESTAMP(6));

SET @insight_report_policy_rows = ROW_COUNT();

UPDATE authz_policy_version
SET version = version + IF(@insight_report_policy_rows > 0, 1, 0)
WHERE id = 1;
