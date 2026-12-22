"""Compare a synthetic V1 export with a disposable V2 projection."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re

from migration_plan import EDGE_TYPES, LABELS, identifier, plan_export

CONTRACT = "writ-v1-migration-reconciliation-fixture/1"


@dataclass(frozen=True, order=True)
class ScopedRecord:
    tenant: str
    project: str
    legacy_id: str


@dataclass(frozen=True, order=True)
class ScopedRelationship:
    tenant: str
    project: str
    kind: str
    source: str
    target: str


@dataclass(frozen=True)
class Lineage:
    key: ScopedRecord | ScopedRelationship
    source_commit: str
    source_sha256: str
    disposition: str

    def __post_init__(self):
        if type(self.key) is ScopedRecord:
            identifier(self.key.legacy_id)
            allowed = LABELS.values()
        elif type(self.key) is ScopedRelationship:
            identifier(self.key.source)
            identifier(self.key.target)
            if type(self.key.kind) is not str or self.key.kind not in EDGE_TYPES:
                raise ValueError("unknown relationship type")
            allowed = ("advisory_knowledge", "review_required")
        else:
            raise ValueError("expected a scoped lineage key")
        identifier(self.key.tenant)
        identifier(self.key.project)
        if (type(self.source_commit) is not str or not re.fullmatch(r"[0-9a-f]{40}", self.source_commit)
                or type(self.source_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.source_sha256)):
            raise ValueError("invalid source binding")
        if self.disposition not in allowed:
            raise ValueError("unknown lineage disposition")


@dataclass(frozen=True)
class Conflict:
    expected: Lineage
    existing: Lineage


@dataclass(frozen=True)
class Reconciliation:
    contract: str
    tenant: str
    project: str
    source_commit: str
    source_sha256: str
    additions: tuple[Lineage, ...]
    unchanged: tuple[Lineage, ...]
    conflicts: tuple[Conflict, ...]
    existing_only: tuple[Lineage, ...]
    rollback_removals: tuple[Lineage, ...]


def reconcile_export(raw, *, existing, source_commit, source_digest, tenant, project):
    """Plan a batch and its inverse over a read-only fixture projection.

    The inverse carries full expected lineage. A future executor must compare
    the current record, including any newly referencing edges, before removal.
    """
    plan = plan_export(raw, source_commit=source_commit, source_digest=source_digest,
                       tenant=tenant, project=project)
    stored = index_lineage(existing, tenant, project)

    targets = [
        (ScopedRecord(tenant, project, row["legacy_id"]), row["disposition"])
        for row in plan["records"]
    ]
    targets.extend(
        (ScopedRelationship(tenant, project, row["type"], row["source"], row["target"]),
         row["disposition"])
        for row in plan["relationships"]
    )

    additions, unchanged, conflicts = [], [], []
    for key, disposition in targets:
        expected = Lineage(key, source_commit, source_digest, disposition)
        prior = stored.pop(key, None)
        if prior is None:
            additions.append(expected)
        elif prior == expected:
            unchanged.append(expected)
        else:
            conflicts.append(Conflict(expected, prior))

    existing_only = tuple(
        stored[key]
        for key_type in (ScopedRecord, ScopedRelationship)
        for key in sorted(key for key in stored if type(key) is key_type)
    )
    return Reconciliation(
        CONTRACT, tenant, project, source_commit, source_digest,
        tuple(additions), tuple(unchanged), tuple(conflicts), existing_only,
        () if conflicts else tuple(reversed(additions)),
    )

def index_lineage(rows, tenant, project):
    stored = {}
    for lineage in rows:
        if (type(lineage) is not Lineage
                or (lineage.key.tenant, lineage.key.project) != (tenant, project)
                or lineage.key in stored):
            raise ValueError("invalid, duplicate or out-of-scope V2 fixture lineage")
        stored[lineage.key] = lineage

    for key in stored:
        if type(key) is ScopedRelationship and (
            ScopedRecord(tenant, project, key.source) not in stored
            or ScopedRecord(tenant, project, key.target) not in stored
        ):
            raise ValueError("V2 fixture relationship has a missing endpoint")
    return stored


@dataclass(frozen=True)
class ProjectedRow:
    lineage: Lineage
    created_by_receipt: str | None


@dataclass(frozen=True)
class ImportReceipt:
    """Read-only projection of a synthetic committed import receipt."""

    receipt_id: str
    plan_sha256: str
    created: tuple[Lineage, ...]


def plan_digest(plan):
    """Bind rollback to exact scope, source and the reviewed before-state comparison."""
    encoded = json.dumps(asdict(plan), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


def validate_rollback_binding(plan, receipt, expected_receipt):
    identifier(expected_receipt)
    if (type(plan) is not Reconciliation or plan.contract != CONTRACT or plan.conflicts
            or plan.rollback_removals != plan.additions[::-1]
            or type(receipt) is not ImportReceipt or receipt.receipt_id != expected_receipt
            or receipt.plan_sha256 != plan_digest(plan) or receipt.created != plan.additions):
        raise ValueError("import receipt differs from the reviewed reconciliation")


def prepare_rollback(plan, receipt, *, expected_receipt, current):
    """Return compare-and-remove preconditions for a disposable rollback rehearsal."""
    validate_rollback_binding(plan, receipt, expected_receipt)
    current = tuple(current)
    if any(type(row) is not ProjectedRow for row in current):
        raise ValueError("expected an observed fixture row")
    indexed = index_lineage((row.lineage for row in current), plan.tenant, plan.project)
    owned = {row.lineage.key: row for row in current if row.created_by_receipt == expected_receipt}
    if owned.keys() != {entry.key for entry in receipt.created}:
        raise ValueError("observed receipt ownership differs from committed additions")
    for entry in receipt.created:
        if owned[entry.key].lineage != entry:
            raise ValueError("receipt-owned row has changed since import")
        del indexed[entry.key]
    index_lineage(indexed.values(), plan.tenant, plan.project)
    return tuple(owned[entry.key] for entry in plan.rollback_removals)


@dataclass(frozen=True)
class RollbackReceipt:
    import_receipt: str
    plan_sha256: str
    removed: tuple[Lineage, ...]

    def __post_init__(self):
        identifier(self.import_receipt)
        if (type(self.plan_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.plan_sha256)
                or type(self.removed) is not tuple or any(type(entry) is not Lineage for entry in self.removed)
                or len({entry.key for entry in self.removed}) != len(self.removed)):
            raise ValueError("invalid stored rollback receipt")


@dataclass(frozen=True)
class RollbackState:
    tenant: str
    project: str
    rows: tuple[ProjectedRow, ...]
    receipts: tuple[RollbackReceipt, ...] = ()

    def __post_init__(self):
        identifier(self.tenant)
        identifier(self.project)
        if (type(self.rows) is not tuple or any(type(row) is not ProjectedRow for row in self.rows)
                or type(self.receipts) is not tuple
                or any(type(receipt) is not RollbackReceipt for receipt in self.receipts)
                or len({receipt.import_receipt for receipt in self.receipts}) != len(self.receipts)):
            raise ValueError("invalid rollback state or duplicate stored receipt")
        if any((entry.key.tenant, entry.key.project) != (self.tenant, self.project)
               for receipt in self.receipts for entry in receipt.removed):
            raise ValueError("stored rollback receipt differs in scope")
        rolled_back = {receipt.import_receipt for receipt in self.receipts}
        if any(row.created_by_receipt in rolled_back for row in self.rows):
            raise ValueError("rolled-back import still owns projection rows")


def confirmed_rollback(state, plan, receipt, *, expected_receipt):
    """Return the stored result for the exact reviewed rollback, if it committed."""
    if type(state) is not RollbackState or type(plan) is not Reconciliation:
        raise ValueError("expected scoped rollback state and reviewed plan")
    if (state.tenant, state.project) != (plan.tenant, plan.project):
        raise ValueError("rollback state differs from reviewed scope")
    validate_rollback_binding(plan, receipt, expected_receipt)
    expected_result = RollbackReceipt(expected_receipt, receipt.plan_sha256, plan.rollback_removals)
    prior = next((entry for entry in state.receipts if entry.import_receipt == expected_receipt), None)
    if prior is not None and prior != expected_result:
        raise ValueError("stored rollback receipt differs from the reviewed rollback")
    return prior


def apply_rollback(state, plan, receipt, *, expected_receipt):
    """Model one atomic compare, removal and receipt write on scoped fixture state."""
    prior = confirmed_rollback(state, plan, receipt, expected_receipt=expected_receipt)
    if prior is not None:
        return state, prior
    removals = prepare_rollback(plan, receipt, expected_receipt=expected_receipt, current=state.rows)
    removed_keys = {row.lineage.key for row in removals}
    kept = tuple(row for row in state.rows if row.lineage.key not in removed_keys)
    result = RollbackReceipt(expected_receipt, receipt.plan_sha256, plan.rollback_removals)
    return RollbackState(state.tenant, state.project, kept, (*state.receipts, result)), result
