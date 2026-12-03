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
    UNKNOWN_RECONCILE = auto()
    QUOTA_EXHAUSTED = auto()
    RECEIPT_ABSENT = auto()
    RECEIPT_FOUND = auto()
    OWNERSHIP_RECOVERED = auto()
    INVALID_RECEIPT = auto()


class Commit(Enum):
    CONFIRMED = auto()
    LOST_BEFORE_COMMIT = auto()
    LOST_AFTER_COMMIT = auto()


class Phase(Enum):
    RESERVED = auto()
    DISPATCH_INTENT = auto()
    UNKNOWN_RECONCILE = auto()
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
    permit: int | None = None


@dataclass(frozen=True)
class State:
    epoch: int
    grant_scope: Scope
    attempt: Attempt | None = None
    next_permit: int = 1

    def next_epoch(self):
        """Advance the model's externally assigned ownership epoch."""
        return replace(self, epoch=self.epoch + 1)


def valid_receipt_identity(key, digest):
    return type(key) is str and bool(key) and type(digest) is str and bool(digest)


def reserve(state, epoch, scope, key, digest):
    """Model a fenced, atomic consume-and-reserve with a single-use grant."""
    if type(epoch) is not int or epoch != state.epoch:
        return state, Outcome.FENCED
    if scope != state.grant_scope:
        return state, Outcome.OUT_OF_SCOPE
    if not valid_receipt_identity(key, digest):
        return state, Outcome.INVALID_RECEIPT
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
    if type(epoch) is not int or epoch != state.epoch:
        return state, Outcome.FENCED
    if reserved is None or reserved != state.attempt or reserved.phase != Phase.RESERVED:
        return state, Outcome.STATE_CONFLICT
    dispatched = replace(reserved, phase=Phase.DISPATCH_INTENT, permit=state.next_permit)
    confirmed = replace(state, attempt=dispatched, next_permit=state.next_permit + 1)
    if commit == Commit.LOST_BEFORE_COMMIT:
        return state, Outcome.COMMIT_UNKNOWN
    if commit == Commit.LOST_AFTER_COMMIT:
        return confirmed, Outcome.COMMIT_UNKNOWN
    if commit != Commit.CONFIRMED:
        raise ValueError("unknown commit fixture")
    return confirmed, Outcome.DISPATCH_INTENT


def observe_completion(state, epoch, observed):
    """Record the fixture observer's exact known completed attempt."""
    if type(epoch) is not int or epoch != state.epoch:
        return state, Outcome.FENCED
    if observed is None or observed != state.attempt or observed.phase != Phase.DISPATCH_INTENT:
        return state, Outcome.STATE_CONFLICT
    return replace(state, attempt=replace(observed, phase=Phase.CONFIRMED)), Outcome.CONFIRMED


@dataclass(frozen=True)
class EffectObservation:
    """A scoped receipt correlation from the fixture's independent effect observer."""

    scope: Scope
    key: str
    digest: str
    permit: int


def reconcile(state, epoch, observation=None):
    """Keep unresolved effects charged and record only exact observer evidence."""
    if type(epoch) is not int or epoch != state.epoch:
        return state, Outcome.FENCED
    attempt = state.attempt
    if attempt is None or attempt.phase not in (Phase.DISPATCH_INTENT, Phase.UNKNOWN_RECONCILE):
        return state, Outcome.STATE_CONFLICT
    if observation is None:
        if attempt.phase is Phase.UNKNOWN_RECONCILE:
            return state, Outcome.UNKNOWN_RECONCILE
        return replace(state, attempt=replace(attempt, phase=Phase.UNKNOWN_RECONCILE)), Outcome.UNKNOWN_RECONCILE
    expected = EffectObservation(attempt.scope, attempt.key, attempt.digest, attempt.permit)
    if (type(observation) is not EffectObservation or type(observation.permit) is not int
            or observation != expected):
        return state, Outcome.STATE_CONFLICT
    return replace(state, attempt=replace(attempt, phase=Phase.CONFIRMED)), Outcome.CONFIRMED
