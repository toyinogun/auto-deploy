"""Route file generation. A bad file here takes an application offline."""

from __future__ import annotations

import pytest

from runtime.adapters import traefik_routes as routes
from runtime.adapters.docker_adapter import hostname


@pytest.fixture(autouse=True)
def isolated_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PAAS_TRAEFIK_DIR", str(tmp_path))


def test_written_route_points_at_the_container():
    routes.write("budget-planner", hostname("budget-planner"), "app-budget-planner-rel1", 8080)
    body = routes.route_file("budget-planner").read_text()
    assert "rule: Host(`budget-planner.apps.localhost`)" in body
    assert "url: http://app-budget-planner-rel1:8080" in body


def test_the_live_container_can_be_read_back():
    routes.write("budget-planner", hostname("budget-planner"), "app-budget-planner-rel1", 8080)
    assert routes.current_container("budget-planner") == "app-budget-planner-rel1"


def test_no_route_file_means_no_live_container():
    assert routes.current_container("never-deployed") is None


def test_rewriting_swaps_the_container_and_leaves_one_file(tmp_path):
    for release in ("rel1", "rel2", "rel3"):
        routes.write("app-x", hostname("app-x"), f"app-app-x-{release}", 8080)
    assert routes.current_container("app-x") == "app-app-x-rel3"
    assert len(list(tmp_path.glob("*.yml"))) == 1


def test_remove_is_safe_to_repeat():
    routes.write("app-y", hostname("app-y"), "c", 8080)
    routes.remove("app-y")
    routes.remove("app-y")
    assert not routes.route_file("app-y").exists()


@pytest.mark.parametrize("bad", ["../etc/passwd", "App", "a", "app name", "app/../x", ""])
def test_a_bad_slug_cannot_write_outside_the_directory(bad):
    with pytest.raises(routes.RouteError, match="invalid slug"):
        routes.write(bad, "x.apps.localhost", "c", 8080)


def test_no_temporary_files_are_left_behind(tmp_path):
    routes.write("app-z", hostname("app-z"), "c", 8080)
    assert [p.name for p in tmp_path.iterdir()] == ["app-z.yml"]


def test_rendered_yaml_parses():
    yaml = pytest.importorskip("yaml", reason="pyyaml not installed")
    parsed = yaml.safe_load(routes.render("app-a", "app-a.apps.localhost", "cont", 3000))
    service = parsed["http"]["services"]["app-a"]["loadBalancer"]["servers"][0]["url"]
    assert service == "http://cont:3000"
    assert parsed["http"]["routers"]["app-a"]["service"] == "app-a"
