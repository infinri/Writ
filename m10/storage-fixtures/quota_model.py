"""Deterministic tenant quota and fenced worker recovery over ledger test doubles."""

from dataclasses import dataclass, replace

from transaction_model import Commit, Outcome, Phase, Scope, State, dispatch_intent, reconcile, reserve

CONTRACT = "writ-tenant-quota-fixture/1"


@dataclass(frozen=True)
class GrantSlot:
    label: str
    state: State


@dataclass(frozen=True)
class Tenant:
    name: str
    limit: int
    grants: tuple[GrantSlot, ...]

    @property
    def in_flight(self):
        return sum(
            grant.state.attempt is not None and grant.state.attempt.phase is not Phase.CONFIRMED
            for grant in self.grants
        )


@dataclass(frozen=True)
class Ledger:
    epoch: int
    tenants: tuple[Tenant, ...]
    next_permit: int = 1

    def next_epoch(self):
        return replace(self, epoch=self.epoch + 1)


def new_ledger(tenant_limits, grant_scopes):
    """Build synthetic tenant limits and exact scoped grants."""
    tenants = {}
    for name, limit in tenant_limits.items():
        if type(name) is not str or not name or type(limit) is not int or limit < 1:
            raise ValueError("invalid fixture tenant or quota")
        tenants[name] = []
    for (name, label), scope in grant_scopes.items():
        if (name not in tenants or type(label) is not str or not label
                or type(scope) is not Scope or scope.tenant != name
                or type(scope.project) is not str or not scope.project):
            raise ValueError("invalid fixture grant identity")
        tenants[name].append(GrantSlot(label, State(1, scope)))
    return Ledger(1, tuple(
        Tenant(name, tenant_limits[name], tuple(sorted(slots, key=lambda slot: slot.label)))
        for name, slots in sorted(tenants.items())
    ))


def find_slot(ledger, scope, label):
    for tenant in ledger.tenants:
        if tenant.name == scope.tenant:
            for slot in tenant.grants:
                if slot.label == label and slot.state.grant_scope == scope:
                    return tenant, slot
    return None


def write_slot(ledger, tenant, slot, state):
    changed_slot = replace(slot, state=state)
    changed_tenant = replace(tenant, grants=tuple(changed_slot if entry is slot else entry for entry in tenant.grants))
    return replace(
        ledger, next_permit=state.next_permit,
        tenants=tuple(changed_tenant if entry is tenant else entry for entry in ledger.tenants),
    )


def next_transaction(ledger, epoch, scope, label):
    if type(epoch) is not int or epoch != ledger.epoch:
        return None, Outcome.FENCED
    found = find_slot(ledger, scope, label)
    if found is None:
        return None, Outcome.OUT_OF_SCOPE
    tenant, slot = found
    state = replace(slot.state, epoch=ledger.epoch, next_permit=ledger.next_permit)
    return (tenant, slot, state), None


def reserve_with_quota(ledger, epoch, scope, label, key, digest, *, commit=Commit.CONFIRMED):
    """Atomically account in-flight capacity with the tenant receipt and grant use."""
    transaction, refusal = next_transaction(ledger, epoch, scope, label)
    if refusal is not None:
        return ledger, refusal
    tenant, slot, state = transaction
    if any(other is not slot and other.state.attempt is not None and other.state.attempt.key == key
           for other in tenant.grants):
        return ledger, Outcome.IDENTITY_CONFLICT
    updated, outcome = reserve(state, epoch, scope, key, digest)
    if outcome is not Outcome.RESERVED:
        return ledger, outcome
    if tenant.in_flight >= tenant.limit:
        return ledger, Outcome.QUOTA_EXHAUSTED
    if commit is Commit.LOST_BEFORE_COMMIT:
        return ledger, Outcome.COMMIT_UNKNOWN
    saved = write_slot(ledger, tenant, slot, updated)
    if commit is Commit.LOST_AFTER_COMMIT:
        return saved, Outcome.COMMIT_UNKNOWN
    if commit is not Commit.CONFIRMED:
        raise ValueError("unknown commit fixture")
    return saved, outcome


def commit_dispatch(ledger, epoch, scope, label, reserved, *, commit=Commit.CONFIRMED):
    """Bind a globally allocated fixture permit to the exact reserved receipt."""
    transaction, refusal = next_transaction(ledger, epoch, scope, label)
    if refusal is not None:
        return ledger, refusal
    tenant, slot, state = transaction
    updated, outcome = dispatch_intent(state, epoch, reserved, commit)
    saved = ledger if updated is state else write_slot(ledger, tenant, slot, updated)
    return saved, outcome


def recover_pending(ledger, epoch, scope, label, observation=None, *, commit=Commit.CONFIRMED):
    """Retain the quota charge until the observer confirms the exact permit."""
    transaction, refusal = next_transaction(ledger, epoch, scope, label)
    if refusal is not None:
        return ledger, refusal
    tenant, slot, state = transaction
    updated, outcome = reconcile(state, epoch, observation)
    if updated is state:
        return ledger, outcome
    if commit is Commit.LOST_BEFORE_COMMIT:
        return ledger, Outcome.COMMIT_UNKNOWN
    saved = write_slot(ledger, tenant, slot, updated)
    if commit is Commit.LOST_AFTER_COMMIT:
        return saved, Outcome.COMMIT_UNKNOWN
    if commit is not Commit.CONFIRMED:
        raise ValueError("unknown commit fixture")
    return saved, outcome


def read_receipt(ledger, epoch, scope, label, key, digest):
    """Discover the exact durable reservation after an ambiguous write."""
    transaction, refusal = next_transaction(ledger, epoch, scope, label)
    if refusal is not None:
        return None, refusal
    _, _, state = transaction
    attempt = state.attempt
    if attempt is None:
        return None, Outcome.RECEIPT_ABSENT
    if (attempt.key, attempt.digest) != (key, digest):
        return None, Outcome.IDENTITY_CONFLICT
    return attempt, Outcome.RECEIPT_FOUND
