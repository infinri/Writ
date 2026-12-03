"""Deterministic tenant quota and fenced worker recovery over ledger test doubles."""

from dataclasses import dataclass, replace

from transaction_model import (
    Attempt, Commit, Outcome, Phase, Scope, State, dispatch_intent, reconcile, reserve, valid_receipt_identity,
)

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
class OwnershipReceipt:
    takeover_id: str
    previous_epoch: int
    committed_epoch: int
    charges: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Ledger:
    epoch: int
    tenants: tuple[Tenant, ...]
    next_permit: int = 1
    ownership_receipts: tuple[OwnershipReceipt, ...] = ()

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


def receipt_key_used_by_other_grant(tenant, slot, key):
    return any(other is not slot and other.state.attempt is not None and other.state.attempt.key == key
               for other in tenant.grants)


def reserve_with_quota(ledger, epoch, scope, label, key, digest, *, commit=Commit.CONFIRMED):
    """Atomically account in-flight capacity with the tenant receipt and grant use."""
    transaction, refusal = next_transaction(ledger, epoch, scope, label)
    if refusal is not None:
        return ledger, refusal
    tenant, slot, state = transaction
    if not valid_receipt_identity(key, digest):
        return ledger, Outcome.INVALID_RECEIPT
    if receipt_key_used_by_other_grant(tenant, slot, key):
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
    tenant, slot, state = transaction
    if not valid_receipt_identity(key, digest):
        return None, Outcome.INVALID_RECEIPT
    attempt = state.attempt
    if attempt is None:
        if receipt_key_used_by_other_grant(tenant, slot, key):
            return None, Outcome.IDENTITY_CONFLICT
        return None, Outcome.RECEIPT_ABSENT
    if (attempt.key, attempt.digest) != (key, digest):
        return None, Outcome.IDENTITY_CONFLICT
    return attempt, Outcome.RECEIPT_FOUND


def recover_ownership(ledger, observed_epoch, recorded_charges, *, takeover_id=None,
                      commit=Commit.CONFIRMED):
    """Model fenced takeover after reconciling durable quotas and receipt identities."""
    if (type(ledger) is not Ledger or type(ledger.epoch) is not int or ledger.epoch < 1
            or type(ledger.next_permit) is not int or ledger.next_permit < 1):
        raise ValueError("invalid ledger ownership or permit counter")
    if type(observed_epoch) is not int or observed_epoch != ledger.epoch:
        return ledger, Outcome.FENCED
    if type(commit) is not Commit or (takeover_id is None and commit is not Commit.CONFIRMED):
        raise ValueError("uncertain ownership commit requires an exact takeover identity")
    if takeover_id is not None:
        if type(takeover_id) is not str or not takeover_id:
            return ledger, Outcome.INVALID_RECEIPT
        if any(receipt.takeover_id == takeover_id for receipt in ledger.ownership_receipts):
            return ledger, Outcome.IDENTITY_CONFLICT
    charges = {}
    permits = set()
    for tenant in ledger.tenants:
        if (type(tenant) is not Tenant or type(tenant.name) is not str or not tenant.name
                or tenant.name in charges or type(tenant.limit) is not int or tenant.limit < 1):
            raise ValueError("invalid or duplicate tenant quota")
        keys = set()
        labels = set()
        for slot in tenant.grants:
            validate_recovered_slot(slot, tenant.name, ledger, keys, labels, permits)
        charges[tenant.name] = tenant.in_flight
        if charges[tenant.name] > tenant.limit:
            raise ValueError("receipt charges exceed tenant quota")
    if (type(recorded_charges) is not dict
            or any(type(value) is not int or value < 0 for value in recorded_charges.values())
            or recorded_charges != charges):
        raise ValueError("durable quota charges differ from receipt states")
    if commit is Commit.LOST_BEFORE_COMMIT:
        return ledger, Outcome.COMMIT_UNKNOWN
    successor = ledger.next_epoch()
    if takeover_id is not None:
        receipt = OwnershipReceipt(takeover_id, ledger.epoch, successor.epoch,
                                   tuple(sorted(charges.items())))
        successor = replace(successor, ownership_receipts=ledger.ownership_receipts + (receipt,))
    if commit is Commit.LOST_AFTER_COMMIT:
        return successor, Outcome.COMMIT_UNKNOWN
    return successor, Outcome.OWNERSHIP_RECOVERED


def read_ownership_receipt(ledger, observed_epoch, takeover_id, previous_epoch):
    """Discover an exact takeover result in a freshly fenced ledger snapshot."""
    if type(observed_epoch) is not int or observed_epoch != ledger.epoch:
        return None, Outcome.FENCED
    if (type(takeover_id) is not str or not takeover_id
            or type(previous_epoch) is not int or not 1 <= previous_epoch <= observed_epoch):
        return None, Outcome.INVALID_RECEIPT
    for receipt in ledger.ownership_receipts:
        if receipt.takeover_id == takeover_id:
            if receipt.previous_epoch != previous_epoch:
                return None, Outcome.IDENTITY_CONFLICT
            return receipt, Outcome.RECEIPT_FOUND
    return None, Outcome.RECEIPT_ABSENT


def validate_recovered_slot(slot, tenant, ledger, keys, labels, permits):
    if (type(slot) is not GrantSlot or type(slot.label) is not str or not slot.label
            or slot.label in labels or type(slot.state) is not State):
        raise ValueError("invalid or duplicate grant slot")
    labels.add(slot.label)
    state = slot.state
    scope = state.grant_scope
    if (type(scope) is not Scope or scope.tenant != tenant or type(scope.project) is not str
            or not scope.project or type(state.epoch) is not int or not 1 <= state.epoch <= ledger.epoch):
        raise ValueError("invalid scoped grant or ownership epoch")
    attempt = state.attempt
    if attempt is None:
        return
    if (type(attempt) is not Attempt or attempt.scope != scope or type(attempt.phase) is not Phase
            or not valid_receipt_identity(attempt.key, attempt.digest) or attempt.key in keys):
        raise ValueError("invalid or duplicate scoped receipt")
    keys.add(attempt.key)
    if attempt.phase is Phase.RESERVED:
        if attempt.permit is not None:
            raise ValueError("reserved receipt cannot already have a permit")
        return
    permit = attempt.permit
    if type(permit) is not int or not 1 <= permit < ledger.next_permit or permit in permits:
        raise ValueError("invalid or duplicate receipt permit")
    permits.add(permit)
