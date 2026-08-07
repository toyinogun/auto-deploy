import pytest

from runtime.adapters.docker_adapter import (
    AppSpec,
    PolicyError,
    build_run_args,
    container_name,
    hostname,
)

GOOD_IMAGE = "registry.local/finance/budget-planner@sha256:" + "a" * 64


def spec(**over) -> AppSpec:
    base = dict(slug="budget-planner", image=GOOD_IMAGE)
    base.update(over)
    return AppSpec(**base)


def test_happy_path_produces_route_and_limits():
    args = build_run_args(spec(), "rel_01J")
    assert "--detach" in args
    assert args[-1] == GOOD_IMAGE
    assert container_name("budget-planner", "rel_01J") in args
    assert f"traefik.http.routers.budget-planner-rel_01J.rule=Host(`{hostname('budget-planner')}`)" in args
    assert "0.5" in args and "512m" in args


def test_security_floor_is_always_applied():
    args = build_run_args(spec(), "rel_1")
    for flag in ("--cap-drop", "--read-only", "--user", "--security-opt", "--health-cmd"):
        assert flag in args, flag
    assert "ALL" in args
    assert "no-new-privileges" in args
    # Nothing that would grant host access may ever appear.
    for forbidden in ("--privileged", "--net=host", "--network=host", "-v", "--volume", "--pid"):
        assert forbidden not in args, forbidden


def test_no_host_port_is_published():
    args = build_run_args(spec(), "rel_1")
    assert "-p" not in args and "--publish" not in args


def test_mutable_tag_is_rejected():
    with pytest.raises(PolicyError, match="digest-pinned"):
        build_run_args(spec(image="registry.local/app:latest"), "rel_1")


def test_resource_ceilings_are_enforced():
    with pytest.raises(PolicyError, match="cpu"):
        build_run_args(spec(cpu=8.0), "rel_1")
    with pytest.raises(PolicyError, match="memory_mb"):
        build_run_args(spec(memory_mb=65536), "rel_1")


def test_reserved_env_cannot_be_overridden():
    with pytest.raises(PolicyError, match="reserved"):
        build_run_args(spec(env={"RELEASE": "fake"}), "rel_1")


@pytest.mark.parametrize("bad", ["Budget", "a", "app_name", "-app", "app-", "app..x", "", "a" * 60])
def test_bad_slugs_are_rejected(bad):
    with pytest.raises(PolicyError, match="slug"):
        build_run_args(spec(slug=bad), "rel_1")


def test_slug_injection_cannot_forge_a_traefik_rule():
    # A slug carrying backticks or spaces would let a caller write their own router rule.
    with pytest.raises(PolicyError, match="slug"):
        build_run_args(spec(slug="app`) || Host(`admin.apps.localhost"), "rel_1")


def test_user_env_is_passed_through():
    args = build_run_args(spec(env={"FEATURE_X": "on"}), "rel_1")
    assert "FEATURE_X=on" in args
