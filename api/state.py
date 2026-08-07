"""The deployment state machine from section 5 of the plan.

Every state change in the database goes through check_transition. Workers cannot invent
a state, and a deployment cannot reach HEALTHY without passing a health probe first.
"""

from __future__ import annotations

from enum import StrEnum


class State(StrEnum):
    QUEUED = "QUEUED"
    FETCHING = "FETCHING"
    BUILDING = "BUILDING"
    SCANNING = "SCANNING"
    PUSHING = "PUSHING"
    DEPLOYING = "DEPLOYING"
    VERIFYING = "VERIFYING"
    HEALTHY = "HEALTHY"
    FAILED = "FAILED"
    ROLLED_BACK = "ROLLED_BACK"


class InvalidTransition(ValueError):
    """A worker tried to move a deployment to a state the machine does not allow."""


# A normal build-and-release job.
BUILD_PATH = (
    State.QUEUED,
    State.FETCHING,
    State.BUILDING,
    State.SCANNING,
    State.PUSHING,
    State.DEPLOYING,
    State.VERIFYING,
    State.HEALTHY,
)

# A rollback re-promotes an existing image digest, so it never fetches or builds.
ROLLBACK_PATH = (
    State.QUEUED,
    State.DEPLOYING,
    State.VERIFYING,
    State.ROLLED_BACK,
)

TERMINAL = frozenset({State.HEALTHY, State.FAILED, State.ROLLED_BACK})

_ALLOWED: dict[State, frozenset[State]] = {
    State.QUEUED: frozenset({State.FETCHING, State.DEPLOYING, State.FAILED}),
    State.FETCHING: frozenset({State.BUILDING, State.FAILED}),
    State.BUILDING: frozenset({State.SCANNING, State.FAILED}),
    State.SCANNING: frozenset({State.PUSHING, State.FAILED}),
    State.PUSHING: frozenset({State.DEPLOYING, State.FAILED}),
    State.DEPLOYING: frozenset({State.VERIFYING, State.FAILED}),
    State.VERIFYING: frozenset({State.HEALTHY, State.ROLLED_BACK, State.FAILED}),
    State.HEALTHY: frozenset(),
    State.FAILED: frozenset(),
    State.ROLLED_BACK: frozenset(),
}


def is_terminal(state: State) -> bool:
    return state in TERMINAL


def next_states(state: State) -> frozenset[State]:
    return _ALLOWED[State(state)]


def check_transition(current: State, requested: State) -> None:
    current, requested = State(current), State(requested)
    if requested not in _ALLOWED[current]:
        allowed = ", ".join(sorted(_ALLOWED[current])) or "none (terminal)"
        raise InvalidTransition(
            f"cannot move deployment from {current} to {requested}; allowed: {allowed}"
        )
