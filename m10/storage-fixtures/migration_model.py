"""Offline compatibility model for synthetic enterprise ledger migration inventories."""

from dataclasses import asdict, dataclass
import hashlib
import json
import re

CONTRACT = "writ-postgresql-migration-fixture/1"
ROW_PROJECTION = "writ-postgresql-fixture-stream/1"
AUTHORITATIVE_STREAMS = (
    "approvals", "audit", "grants", "ownership", "permits", "quota", "receipts", "trusted-time",
)


def is_digest(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def portable_text(value):
    """Match the text representable in both SQLite and PostgreSQL UTF-8 projections."""
    return type(value) is str and re.search(r"[\x00\ud800-\udfff]", value) is None


@dataclass(frozen=True)
class Schema:
    dialect: str
    revision: int
    fingerprint: str

    def __post_init__(self):
        if (type(self.dialect) is not str or self.dialect not in ("sqlite", "postgresql")
                or type(self.revision) is not int
                or self.revision < 1 or not is_digest(self.fingerprint)):
            raise ValueError("invalid fixture schema identity")


@dataclass(frozen=True)
class Stream:
    name: str
    records: int
    digest: str

    def __post_init__(self):
        if (type(self.name) is not str or self.name not in AUTHORITATIVE_STREAMS
                or type(self.records) is not int or self.records < 0 or not is_digest(self.digest)):
            raise ValueError("invalid authoritative stream projection")


@dataclass(frozen=True)
class Inventory:
    scope: tuple[str, str]
    schema: Schema
    streams: tuple[Stream, ...]

    def __post_init__(self):
        if (type(self.scope) is not tuple or len(self.scope) != 2
                or any(not portable_text(value) or not value for value in self.scope)
                or type(self.schema) is not Schema or type(self.streams) is not tuple
                or any(type(stream) is not Stream for stream in self.streams)
                or tuple(stream.name for stream in self.streams) != AUTHORITATIVE_STREAMS):
            raise ValueError("migration inventory requires exact scope and authoritative streams")

    @property
    def digest(self):
        record = {"contract": CONTRACT, **asdict(self)}
        raw = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("ascii")
        return hashlib.sha256(raw).hexdigest()


def normalized_value(value):
    """Require JSON data without lossy coercions or dialect-dependent floats."""
    if type(value) is dict:
        return all(portable_text(key) and normalized_value(item) for key, item in value.items())
    if type(value) is list:
        return all(normalized_value(item) for item in value)
    return value is None or type(value) in (bool, int) or portable_text(value)


def inventory_from_rows(scope, schema, streams):
    """Derive stream inventories from normalized, uniquely identified fixture rows."""
    if (type(scope) is not tuple or len(scope) != 2
            or any(not portable_text(value) or not value for value in scope)):
        raise ValueError("migration row export requires an exact scope")
    if type(streams) is not dict or streams.keys() != set(AUTHORITATIVE_STREAMS):
        raise ValueError("migration row export requires every authoritative stream")
    expected_scope = list(scope)
    inventory = []
    for name in AUTHORITATIVE_STREAMS:
        rows = streams[name]
        if type(rows) is not list:
            raise ValueError(f"invalid rows for {name}")
        by_identity = {}
        for row in rows:
            if (type(row) is not dict or row.keys() != {"scope", "identity", "payload"}
                    or type(row["scope"]) is not list or row["scope"] != expected_scope
                    or not portable_text(row["identity"]) or not row["identity"]
                    or type(row["payload"]) is not dict or not normalized_value(row["payload"])):
                raise ValueError(f"invalid normalized row in {name}")
            identity = row["identity"]
            if identity in by_identity:
                raise ValueError(f"duplicate authoritative identity in {name}")
            by_identity[identity] = row["payload"]
        document = {"contract": ROW_PROJECTION, "scope": scope, "stream": name, "rows": by_identity}
        raw = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("ascii")
        inventory.append(Stream(name, len(rows), hashlib.sha256(raw).hexdigest()))
    return Inventory(scope, schema, tuple(inventory))


@dataclass(frozen=True)
class MigrationPlan:
    source_digest: str
    staged_digest: str
    target_schema: Schema
    steps: tuple[str, ...]


def plan_migration(source, staged, *, expected_source_digest, expected_target_schema,
                   supported_sources, target_runtime_schemas, previous_runtime_schemas):
    """Bind a staged conversion or same-store expansion to exact supported schemas."""
    if (type(source) is not Inventory or type(staged) is not Inventory
            or not is_digest(expected_source_digest) or source.digest != expected_source_digest):
        raise ValueError("migration source inventory differs from expected digest")
    before, after = source.schema, staged.schema
    if (type(expected_target_schema) is not Schema or after != expected_target_schema
            or before not in supported_sources or after.dialect != "postgresql"
            or before not in previous_runtime_schemas or after not in target_runtime_schemas):
        raise ValueError("migration schemas or runtimes are incompatible")
    if source.scope != staged.scope or source.streams != staged.streams:
        raise ValueError("staged inventory differs from authoritative source projection")
    if before.dialect == after.dialect:
        if after.revision <= before.revision or after not in previous_runtime_schemas:
            raise ValueError("same-store migration requires dual-compatible schema expansion")
        preparation = "verify-compatible-schema-expansion"
    else:
        preparation = "verify-staged-cross-dialect-conversion"
    return MigrationPlan(source.digest, staged.digest, after, (
        preparation, "reconcile-authoritative-streams", "request-operator-review",
    ))


@dataclass(frozen=True)
class WriterAdmissionReadback:
    scope: tuple[str, str]
    source_digest: str
    staged_digest: str
    observed_epoch: int
    admitted_epoch: int | None


def plan_rollback(plan, retained, staged, *, current_epoch, admission=None):
    """Plan rollback after determining durable writer admission."""
    if (type(plan) is not MigrationPlan or type(retained) is not Inventory or type(staged) is not Inventory
            or type(current_epoch) is not int or current_epoch < 1
            or retained.digest != plan.source_digest or staged.scope != retained.scope
            or staged.schema != plan.target_schema):
        raise ValueError("rollback inventories differ from migration plan")
    if admission is None:
        return ("discover-durable-writer-admission",)
    if (type(admission) is not WriterAdmissionReadback
            or admission.scope != retained.scope or admission.source_digest != plan.source_digest
            or admission.staged_digest != plan.staged_digest
            or type(admission.observed_epoch) is not int or admission.observed_epoch != current_epoch):
        raise ValueError("writer admission readback differs from the migration or current fence")
    if admission.admitted_epoch is not None:
        if type(admission.admitted_epoch) is not int or not 1 <= admission.admitted_epoch <= current_epoch:
            raise ValueError("invalid writer admission epoch")
        return ("request-reviewed-write-recovery",)
    if staged.digest != plan.staged_digest:
        raise ValueError("rollback inventories differ from migration plan")
    return ("preserve-staged-target", "verify-retained-source", "request-rollback-review")
