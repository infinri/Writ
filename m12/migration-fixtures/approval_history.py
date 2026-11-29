"""Compare historical approval rows in a stopped-writer migration rehearsal."""

from dataclasses import asdict, dataclass
import json
import re

from migration_plan import identifier
from release_evidence import sha256

CONTRACT = "writ-legacy-approval-history-comparison-fixture/1"
KINDS = (
    "approval-request", "audit-event", "challenge", "decision", "grant",
    "grant-use", "receipt", "revocation",
)
COLLISION_KINDS = frozenset(("approval-request", "audit-event", "challenge", "grant", "grant-use"))


def is_digest(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


@dataclass(frozen=True, order=True)
class HistoricalRow:
    kind: str
    identity_sha256: str
    content_sha256: str

    def __post_init__(self):
        if (self.kind not in KINDS or not is_digest(self.identity_sha256)
                or not is_digest(self.content_sha256)):
            raise ValueError("invalid historical row binding")


@dataclass(frozen=True)
class HistorySnapshot:
    tenant: str
    project: str
    schema_sha256: str
    rows: tuple[HistoricalRow, ...]

    def __post_init__(self):
        identifier(self.tenant)
        identifier(self.project)
        if (not is_digest(self.schema_sha256) or type(self.rows) is not tuple
                or any(type(row) is not HistoricalRow for row in self.rows)):
            raise ValueError("invalid history snapshot")
        keys = {(row.kind, row.identity_sha256) for row in self.rows}
        if len(keys) != len(self.rows):
            raise ValueError("duplicate historical row identity")

    @property
    def digest(self):
        projected = {
            "contract": CONTRACT,
            "tenant": self.tenant,
            "project": self.project,
            "schema_sha256": self.schema_sha256,
            "rows": [asdict(row) for row in sorted(self.rows)],
        }
        return sha256(json.dumps(projected, sort_keys=True, separators=(",", ":")).encode("ascii"))


@dataclass(frozen=True)
class HistoryComparison:
    source_sha256: str
    staged_sha256: str
    row_counts: tuple[tuple[str, int], ...]


def compare_carried_history(source, staged, *, expected_source_sha256, expected_staged_schema):
    """Verify equality of one carried historical projection and return its comparison."""
    if (type(source) is not HistorySnapshot or type(staged) is not HistorySnapshot
            or not is_digest(expected_source_sha256) or source.digest != expected_source_sha256):
        raise ValueError("history differs from the pinned source snapshot")
    if (source.tenant, source.project) != (staged.tenant, staged.project):
        raise ValueError("historical snapshots differ in scope")
    if (not is_digest(expected_staged_schema) or staged.schema_sha256 != expected_staged_schema
            or staged.schema_sha256 == source.schema_sha256):
        raise ValueError("staged history differs from the reviewed schema transition")
    if not COLLISION_KINDS.issubset(row.kind for row in source.rows):
        raise ValueError("source history is missing required collision records")
    if sorted(source.rows) != sorted(staged.rows):
        raise ValueError("carried historical rows differ from the pinned source")
    counts = tuple((kind, sum(row.kind == kind for row in source.rows)) for kind in KINDS)
    return HistoryComparison(source.digest, staged.digest, counts)
