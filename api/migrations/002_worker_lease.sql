-- A worker claims a job by taking a lease. If the worker dies mid-build the lease goes
-- stale and a reaper fails the job, rather than leaving it stuck forever.
alter table deployments
    add column claimed_at timestamptz,
    add column worker_id  text;

create index deployments_claimable on deployments (created_at) where state = 'QUEUED';
create index deployments_leased on deployments (claimed_at) where claimed_at is not null;
