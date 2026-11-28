"""Compare a synthetic V1 export with a disposable V2 projection."""

from dataclasses import dataclass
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
    stored = {}
    for lineage in existing:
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
        CONTRACT, tuple(additions), tuple(unchanged), tuple(conflicts), existing_only,
        () if conflicts else tuple(reversed(additions)),
    )
