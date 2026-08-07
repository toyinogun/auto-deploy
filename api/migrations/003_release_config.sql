-- The container that is actually serving a release. Needed to retire the previous
-- container only after the new one is healthy, and to find it again after a restart.
alter table releases
    add column container_name text,
    add column retired_at     timestamptz;

-- A rollback names the release it re-promotes, so the audit trail says what it went back to.
alter table deployments
    add column rollback_to_release uuid references releases(id);
