import pytest

from api.state import (
    BUILD_PATH,
    ROLLBACK_PATH,
    State,
    InvalidTransition,
    is_terminal,
    next_states,
    check_transition,
)


def test_the_documented_happy_path_is_walkable():
    current = State.QUEUED
    for nxt in BUILD_PATH[1:]:
        check_transition(current, nxt)
        current = nxt
    assert current is State.HEALTHY
    assert is_terminal(current)


def test_rollback_skips_build_stages():
    current = State.QUEUED
    for nxt in ROLLBACK_PATH[1:]:
        check_transition(current, nxt)
        current = nxt
    assert current is State.ROLLED_BACK
    assert State.BUILDING not in ROLLBACK_PATH


@pytest.mark.parametrize("state", list(State))
def test_every_non_terminal_state_can_fail(state):
    if is_terminal(state):
        assert State.FAILED not in next_states(state)
    else:
        assert State.FAILED in next_states(state)


@pytest.mark.parametrize("state", [State.HEALTHY, State.FAILED, State.ROLLED_BACK])
def test_terminal_states_have_no_exit(state):
    assert is_terminal(state)
    assert next_states(state) == frozenset()
    with pytest.raises(InvalidTransition):
        check_transition(state, State.QUEUED)


def test_cannot_skip_verification_to_reach_healthy():
    with pytest.raises(InvalidTransition):
        check_transition(State.DEPLOYING, State.HEALTHY)
    with pytest.raises(InvalidTransition):
        check_transition(State.QUEUED, State.HEALTHY)


def test_cannot_go_backwards():
    with pytest.raises(InvalidTransition):
        check_transition(State.BUILDING, State.FETCHING)


def test_a_state_cannot_transition_to_itself():
    for state in State:
        assert state not in next_states(state)


def test_scanning_gates_the_registry_push():
    # A blocking scan finding must be able to stop a release before it is pushed.
    assert next_states(State.BUILDING) == frozenset({State.SCANNING, State.FAILED})
    assert State.PUSHING not in next_states(State.BUILDING)


def test_error_message_names_both_states():
    with pytest.raises(InvalidTransition, match="BUILDING.*QUEUED"):
        check_transition(State.BUILDING, State.QUEUED)
