"""Pure transition fixture for scoped ledger reservation and worker fencing."""

from dataclasses import dataclass, replace
from enum import Enum, auto

CONTRACT = "writ-ledger-transition-fixture/1"


class Outcome(Enum):
    RESERVED = auto()
    RESUMED = auto()
    DISPATCH_INTENT = auto()
    CONFIRMED = auto()
    FENCED = auto()
    OUT_OF_SCOPE = auto()
    GRANT_EXHAUSTED = auto()
    IDENTITY_CONFLICT = auto()
    STATE_CONFLICT = auto()
    COMMIT_UNKNOWN = auto()


class Commit(Enum):
    CONFIRMED = auto()
    LOST_BEFORE_COMMIT = auto()
    LOST_AFTER_COMMIT = auto()


class Phase(Enum):
    RESERVED = auto()
    DISPATCH_INTENT = auto()
    CONFIRMED = auto()


@dataclass(frozen=True)
class Scope:
    tenant: str
    project: str


@dataclass(frozen=True)
class Attempt:
    scope: Scope
    key: str
    digest: str
    phase: Phase = Phase.RESERVED


@dataclass(frozen=True)
class State:
    epoch: int
    grant_scope: Scope
    attempt: Attempt | None = None

    def next_epoch(self):
        """Advance the model's externally assigned ownership epoch."""
        return replace(self, epoch=self.epoch + 1)


def reserve(state, epoch, scope, key, digest):
    """Model a fenced, atomic consume-and-reserve with a single-use grant."""
    if epoch != state.epoch:
        return state, Outcome.FENCED
    if scope != state.grant_scope:
        return state, Outcome.OUT_OF_SCOPE
    if state.attempt is None:
        return replace(state, attempt=Attempt(scope, key, digest)), Outcome.RESERVED
    if state.attempt.key != key:
        return state, Outcome.GRANT_EXHAUSTED
    if state.attempt.digest != digest:
        return state, Outcome.IDENTITY_CONFLICT
    if state.attempt.phase != Phase.RESERVED:
        return state, Outcome.STATE_CONFLICT
    return state, Outcome.RESUMED


def dispatch_intent(state, epoch, reserved, commit=Commit.CONFIRMED):
    """Model a single transition to a durable dispatch intent and lost replies."""
    if epoch != state.epoch:
        return state, Outcome.FENCED
    if reserved is None or reserved != state.attempt or reserved.phase != Phase.RESERVED:
        return state, Outcome.STATE_CONFLICT
    confirmed = replace(state, attempt=replace(reserved, phase=Phase.DISPATCH_INTENT))
    if commit == Commit.LOST_BEFORE_COMMIT:
        return state, Outcome.COMMIT_UNKNOWN
    if commit == Commit.LOST_AFTER_COMMIT:
        return confirmed, Outcome.COMMIT_UNKNOWN
    if commit != Commit.CONFIRMED:
        raise ValueError("unknown commit fixture")
    return confirmed, Outcome.DISPATCH_INTENT


def observe_completion(state, epoch, observed):
    """Record the fixture observer's exact known completed attempt."""
    if epoch != state.epoch:
        return state, Outcome.FENCED
    if observed is None or observed != state.attempt or observed.phase != Phase.DISPATCH_INTENT:
        return state, Outcome.STATE_CONFLICT
    return replace(state, attempt=replace(observed, phase=Phase.CONFIRMED)), Outcome.CONFIRMED
