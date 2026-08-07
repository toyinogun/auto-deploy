"""Integration tests against a real Postgres. No database is mocked away."""

from __future__ import annotations

import json
import os
import uuid

import pytest

TOKENS = {
    "tok-finance-lead": {"sub": "lead@corp", "email": "lead@corp", "groups": ["grp-finance"]},
    "tok-finance-viewer": {"sub": "view@corp", "email": "view@corp", "groups": ["grp-finance-ro"]},
    "tok-outsider": {"sub": "nosy@corp", "email": "nosy@corp", "groups": ["grp-marketing"]},
}
os.environ.setdefault("PAAS_ENV", "dev")
os.environ["PAAS_DEV_TOKENS"] = json.dumps(TOKENS)

from fastapi.testclient import TestClient  # noqa: E402

from api import db  # noqa: E402
from api.main import create_app  # noqa: E402

LEAD = {"Authorization": "Bearer tok-finance-lead"}
VIEWER = {"Authorization": "Bearer tok-finance-viewer"}
OUTSIDER = {"Authorization": "Bearer tok-outsider"}


@pytest.fixture(scope="session", autouse=True)
def schema():
    db.migrate()


@pytest.fixture(scope="session")
def client():
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture()
def team():
    """A fresh team per test so tests do not see each other's apps."""
    name = f"finance-{uuid.uuid4().hex[:8]}"
    with db.pool().connection() as conn:
        conn.execute(
            "insert into teams (name, directory_group_id) values (%s, 'grp-finance')", (name,)
        )
    return name


def make_app(client, team, name="Budget Planner", **over):
    body = {"name": name, "team": team, **over}
    return client.post("/v1/apps", json=body, headers=LEAD)


def test_healthz_reaches_the_database(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_missing_token_is_rejected(client, team):
    r = client.post("/v1/apps", json={"name": "X App", "team": team})
    assert r.status_code == 401
    assert r.json()["error"] == "unauthenticated"


def test_bogus_token_is_rejected(client, team):
    r = client.get("/v1/apps", headers={"Authorization": "Bearer made-up"})
    assert r.status_code == 401


def test_create_app_generates_slug_and_hostname(client, team):
    r = make_app(client, team, name="Budget Planner")
    assert r.status_code == 201, r.text
    body = r.json()
    # Slugs stay unique forever, so a repeat run yields budget-planner-2. The invariant is
    # that the slug derives from the name and the hostname derives from the slug.
    assert body["slug"].startswith("budget-planner")
    assert body["hostname"] == f"{body['slug']}.apps.localhost"
    assert body["url"] == f"http://{body['hostname']}"
    assert body["status"] == "ACTIVE"


def test_user_cannot_choose_the_hostname(client, team):
    r = client.post(
        "/v1/apps",
        json={"name": "Sneaky App", "team": team, "hostname": "sso.apps.localhost"},
        headers=LEAD,
    )
    assert r.status_code == 201
    body = r.json()
    assert body["hostname"] != "sso.apps.localhost"
    assert body["hostname"].startswith("sneaky-app")


def test_resource_request_above_ceiling_is_rejected(client, team):
    r = client.post(
        "/v1/apps", json={"name": "Greedy App", "team": team, "cpu": 64}, headers=LEAD
    )
    assert r.status_code == 422


def test_duplicate_names_get_distinct_slugs(client, team):
    a = make_app(client, team, name="Reports").json()
    b = make_app(client, team, name="Reports").json()
    assert a["slug"] != b["slug"]
    assert b["slug"].startswith("reports-")


def test_outsider_cannot_create_an_app_for_another_team(client, team):
    r = client.post("/v1/apps", json={"name": "Steal App", "team": team}, headers=OUTSIDER)
    assert r.status_code == 403


def test_outsider_cannot_read_the_app(client, team):
    app_id = make_app(client, team).json()["id"]
    assert client.get(f"/v1/apps/{app_id}", headers=OUTSIDER).status_code == 403


def test_listing_only_shows_apps_the_caller_can_see(client, team):
    make_app(client, team, name="Private Report")
    slugs = {a["slug"] for a in client.get("/v1/apps", headers=OUTSIDER).json()}
    assert "private-report" not in slugs
    assert "private-report" in {a["slug"] for a in client.get("/v1/apps", headers=LEAD).json()}


def test_deploy_returns_a_queued_job_immediately(client, team):
    app_id = make_app(client, team).json()["id"]
    r = client.post(f"/v1/apps/{app_id}/deployments", json={"git_ref": "main"}, headers=LEAD)
    assert r.status_code == 202
    assert r.json()["state"] == "QUEUED"
    assert r.json()["requested_ref"] == "main"


def test_viewer_cannot_deploy(client, team):
    app_id = make_app(client, team, access_groups=["grp-finance-ro"]).json()["id"]
    assert client.get(f"/v1/apps/{app_id}", headers=VIEWER).status_code == 200
    r = client.post(f"/v1/apps/{app_id}/deployments", json={"git_ref": "main"}, headers=VIEWER)
    assert r.status_code == 403


def test_retry_with_same_idempotency_key_returns_the_same_job(client, team):
    app_id = make_app(client, team).json()["id"]
    headers = LEAD | {"Idempotency-Key": "abc-123"}
    first = client.post(f"/v1/apps/{app_id}/deployments", json={"git_ref": "main"}, headers=headers)
    second = client.post(f"/v1/apps/{app_id}/deployments", json={"git_ref": "main"}, headers=headers)
    assert first.json()["id"] == second.json()["id"]
    assert len(client.get(f"/v1/apps/{app_id}/deployments", headers=LEAD).json()) == 1


def test_second_concurrent_deployment_is_refused(client, team):
    app_id = make_app(client, team).json()["id"]
    client.post(f"/v1/apps/{app_id}/deployments", json={"git_ref": "main"}, headers=LEAD)
    r = client.post(f"/v1/apps/{app_id}/deployments", json={"git_ref": "other"}, headers=LEAD)
    assert r.status_code == 409
    assert r.json()["error"] == "deployment_in_flight"


def test_queued_event_is_recorded(client, team):
    app_id = make_app(client, team).json()["id"]
    dep_id = client.post(
        f"/v1/apps/{app_id}/deployments", json={"git_ref": "main"}, headers=LEAD
    ).json()["id"]
    events = client.get(f"/v1/deployments/{dep_id}/events", headers=LEAD).json()
    assert [e["state"] for e in events] == ["QUEUED"]
    assert events[0]["seq"] == 1


def test_denied_deploy_is_audited(client, team):
    app_id = make_app(client, team, access_groups=["grp-finance-ro"]).json()["id"]
    client.post(f"/v1/apps/{app_id}/deployments", json={"git_ref": "main"}, headers=VIEWER)
    with db.pool().connection() as conn:
        row = conn.execute(
            "select * from audit_events where target = %s and result = 'DENIED'", (app_id,)
        ).fetchone()
    assert row is not None
    assert row["actor"] == "view@corp"
    assert row["action"] == "deployment.create"


def test_unknown_app_is_404_and_carries_a_request_id(client):
    r = client.get(f"/v1/apps/{uuid.uuid4()}", headers=LEAD)
    assert r.status_code == 404
    assert r.json()["request_id"]
    assert r.headers["X-Request-Id"]


def test_denied_app_creation_is_audited(client, team):
    client.post("/v1/apps", json={"name": "Steal App", "team": team}, headers=OUTSIDER)
    with db.pool().connection() as conn:
        row = conn.execute(
            "select * from audit_events where action = 'app.create' and result = 'DENIED'"
            " and target = 'Steal App' order by id desc limit 1"
        ).fetchone()
    assert row is not None and row["actor"] == "nosy@corp"


@pytest.mark.parametrize("bogus", ["not-a-uuid", "'; drop table apps; --", "123", "../../etc"])
def test_a_hallucinated_id_is_not_found_rather_than_a_crash(client, bogus):
    """Identifiers arrive from a language model, so malformed ones must fail cleanly."""
    for path in (f"/v1/apps/{bogus}", f"/v1/deployments/{bogus}", f"/v1/apps/{bogus}/logs"):
        response = client.get(path, headers=LEAD)
        assert response.status_code == 404, (path, response.status_code)
