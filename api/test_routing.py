"""Route generation. A mistake here misroutes traffic between internal applications."""

from __future__ import annotations

import pytest

from api.services import routing


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("PAAS_TRAEFIK_TOKEN", "edge-secret")


def row(slug="budget-planner", container="app-budget-planner-rel1", port=8080):
    return {
        "slug": slug,
        "hostname": f"{slug}.apps.localhost",
        "port": port,
        "container_name": container,
    }


def test_a_live_release_produces_a_router_and_a_service():
    config = routing.build_config([row()])
    router = config["http"]["routers"]["budget-planner"]
    service = config["http"]["services"]["budget-planner"]
    assert router["rule"] == "Host(`budget-planner.apps.localhost`)"
    assert router["service"] == "budget-planner"
    assert service["loadBalancer"]["servers"] == [
        {"url": "http://app-budget-planner-rel1:8080"}
    ]


def test_nothing_deployed_is_valid_and_empty():
    config = routing.build_config([])
    assert config == {"http": {"routers": {}, "services": {}}}


def test_each_app_gets_exactly_one_backend():
    config = routing.build_config([row("a"), row("b", "app-b-rel1")])
    assert set(config["http"]["routers"]) == {"a", "b"}
    for service in config["http"]["services"].values():
        assert len(service["loadBalancer"]["servers"]) == 1


def test_apps_do_not_share_a_hostname():
    config = routing.build_config([row("a"), row("b", "app-b-rel1")])
    rules = [r["rule"] for r in config["http"]["routers"].values()]
    assert len(set(rules)) == len(rules)


def test_a_custom_port_is_carried_into_the_backend_url():
    config = routing.build_config([row(port=3000)])
    url = config["http"]["services"]["budget-planner"]["loadBalancer"]["servers"][0]["url"]
    assert url.endswith(":3000")


# --- the edge router's credential -------------------------------------------


def test_correct_token_is_accepted():
    assert routing.token_matches("Bearer edge-secret") is True


@pytest.mark.parametrize(
    "presented",
    [None, "", "edge-secret", "Bearer", "Bearer wrong", "Basic edge-secret", "bearer edge-secre"],
)
def test_anything_else_is_rejected(presented):
    assert routing.token_matches(presented) is False


def test_lowercase_scheme_is_still_accepted():
    assert routing.token_matches("bearer edge-secret") is True


def test_missing_configuration_fails_loudly(monkeypatch):
    monkeypatch.delenv("PAAS_TRAEFIK_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="PAAS_TRAEFIK_TOKEN"):
        routing.token_matches("Bearer anything")
