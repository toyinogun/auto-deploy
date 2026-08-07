"""Build worker tests. The queue tests hit a real Postgres; the rest are pure functions."""

from __future__ import annotations

import os
import uuid

import pytest

os.environ.setdefault("PAAS_ENV", "dev")

from api import db  # noqa: E402
from api.services import deployments as dep_svc  # noqa: E402
from api.state import State  # noqa: E402
from workers import queue  # noqa: E402
from workers.builder import build, github, scan  # noqa: E402


# --- queue ------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def schema():
    db.migrate()


@pytest.fixture(autouse=True)
def drain_queue():
    """The queue is global, so leftovers from other tests would be claimed first."""
    with db.pool().connection() as conn:
        conn.execute(
            "delete from deployments where state not in ('HEALTHY', 'FAILED', 'ROLLED_BACK')"
        )
        conn.commit()


@pytest.fixture()
def app_id():
    with db.pool().connection() as conn:
        team = conn.execute(
            "insert into teams (name, directory_group_id) values (%s, 'grp-t')returning id",
            (f"t-{uuid.uuid4().hex[:8]}",),
        ).fetchone()
        slug = f"queue-{uuid.uuid4().hex[:8]}"
        row = conn.execute(
            "insert into apps (slug, name, team_id, hostname) values (%s, %s, %s, %s)"
            " returning id",
            (slug, slug, team["id"], f"{slug}.apps.localhost"),
        ).fetchone()
        conn.commit()
    return str(row["id"])


def queue_job(app_id: str, ref: str = "main") -> str:
    with db.pool().connection() as conn:
        job = dep_svc.create(conn, None, app_id, ref)
        conn.commit()
    return job.id


def test_claim_moves_the_job_out_of_queued(app_id):
    job_id = queue_job(app_id)
    with db.pool().connection() as conn:
        claimed = queue.claim(conn, "worker-1")
        conn.commit()
    assert str(claimed["id"]) == job_id
    assert claimed["state"] == State.FETCHING
    assert claimed["worker_id"] == "worker-1"
    assert claimed["claimed_at"] is not None


def test_a_claimed_job_is_not_handed_out_twice(app_id):
    queue_job(app_id)
    with db.pool().connection() as conn:
        first = queue.claim(conn, "worker-1")
        conn.commit()
    with db.pool().connection() as conn:
        second = queue.claim(conn, "worker-2")
        conn.commit()
    assert first is not None
    # Nothing else is queued for this app, and the claimed job must not reappear.
    assert second is None or str(second["id"]) != str(first["id"])


def test_empty_queue_returns_none():
    with db.pool().connection() as conn:
        # Drain anything other tests left behind, then confirm None.
        while queue.claim(conn, "drain") is not None:
            pass
        assert queue.claim(conn, "drain") is None
        conn.rollback()


def test_reaper_fails_a_job_whose_worker_died(app_id):
    job_id = queue_job(app_id)
    with db.pool().connection() as conn:
        queue.claim(conn, "doomed-worker")
        conn.execute(
            "update deployments set claimed_at = now() - interval '2 hours' where id = %s",
            (job_id,),
        )
        reaped = queue.reap_stale(conn, lease_seconds=1800)
        row = dep_svc.get(conn, job_id)
        conn.commit()
    assert job_id in reaped
    assert row["state"] == State.FAILED
    assert row["failure_code"] == "WORKER_LOST"


def test_reaper_leaves_a_fresh_lease_alone(app_id):
    job_id = queue_job(app_id)
    with db.pool().connection() as conn:
        queue.claim(conn, "busy-worker")
        assert queue.reap_stale(conn, lease_seconds=1800) == []
        assert dep_svc.get(conn, job_id)["state"] == State.FETCHING
        conn.rollback()


# --- source fetch -----------------------------------------------------------


@pytest.mark.parametrize("repo", ["notaslash", "a/b/c", "owner/../etc", "owner/re po", ""])
def test_bad_repository_names_are_refused(repo, monkeypatch):
    monkeypatch.setenv("PAAS_GITHUB_TOKEN", "t")
    with pytest.raises(github.SourceError, match="invalid repository"):
        github.resolve_ref(repo, "main")


def test_missing_token_is_an_explicit_error(monkeypatch, tmp_path):
    monkeypatch.delenv("PAAS_GITHUB_TOKEN", raising=False)
    with pytest.raises(github.SourceError, match="PAAS_GITHUB_TOKEN"):
        github.resolve_ref("owner/repo", "main")


def test_fetch_refuses_a_mutable_ref(monkeypatch, tmp_path):
    monkeypatch.setenv("PAAS_GITHUB_TOKEN", "t")
    with pytest.raises(github.SourceError, match="non-immutable"):
        github.fetch_commit("owner/repo", "main", tmp_path)


def test_fetch_refuses_a_short_sha(monkeypatch, tmp_path):
    monkeypatch.setenv("PAAS_GITHUB_TOKEN", "t")
    with pytest.raises(github.SourceError, match="non-immutable"):
        github.fetch_commit("owner/repo", "abc1234", tmp_path)


def test_redaction_removes_the_token():
    assert github._redact("failed for ghp_secret123", "ghp_secret123") == "failed for ***"


# --- image naming -----------------------------------------------------------


def test_image_tag_carries_the_commit(monkeypatch):
    monkeypatch.setenv("PAAS_REGISTRY", "registry.internal")
    tag = build.image_tag("budget-planner", "a" * 40)
    assert tag == "registry.internal/apps/budget-planner:git-" + "a" * 12


# --- scan gate --------------------------------------------------------------


def test_clean_report_does_not_block():
    assert scan.parse_report({"Results": []}).blocked is False
    assert scan.parse_report({}).summary() == "no blocking vulnerabilities"


def test_vulnerability_blocks_the_release():
    report = {"Results": [{"Vulnerabilities": [{"VulnerabilityID": "CVE-1", "PkgName": "openssl"}]}]}
    result = scan.parse_report(report)
    assert result.blocked is True
    assert "CVE-1 in openssl" in result.summary()


def test_committed_secret_blocks_the_release():
    report = {"Results": [{"Target": "app/config.py", "Secrets": [{"RuleID": "aws-access-key"}]}]}
    result = scan.parse_report(report)
    assert result.blocked is True
    assert "aws-access-key" in result.summary()


def test_summary_truncates_a_long_finding_list():
    report = {"Results": [{"Vulnerabilities": [
        {"VulnerabilityID": f"CVE-{i}", "PkgName": "p"} for i in range(25)
    ]}]}
    summary = scan.parse_report(report).summary()
    assert "25 blocking findings" in summary
    assert "and 15 more" in summary


def test_scanner_is_mandatory(monkeypatch):
    monkeypatch.setattr(scan.shutil, "which", lambda _: None)
    with pytest.raises(scan.ScannerUnavailable, match="unscanned"):
        scan.require_scanner()
