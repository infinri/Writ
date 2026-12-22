"""Compare historical approval rows in a stopped-writer migration rehearsal."""

from dataclasses import asdict, dataclass
import json
import re

from migration_plan import exact_fields, identifier, unique_fields
from release_evidence import sha256

CONTRACT = "writ-legacy-approval-history-comparison-fixture/1"
PROJECTION = "writ-legacy-approval-history-projection-fixture/1"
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


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _reject_noninteger(token):
    raise ValueError("normalize noninteger historical values before projection")


def _identity(kind, row_id):
    if type(kind) is not str or kind not in KINDS:
        raise ValueError("unknown historical row kind")
    return kind, identifier(row_id)


def project_history(raw):
    """Build a snapshot from one normalized reader export with exact history links."""
    export = json.loads(raw, object_pairs_hook=unique_fields, parse_float=_reject_noninteger,
                        parse_constant=_reject_noninteger)
    exact_fields(export, {"contract", "tenant", "project", "schema_sha256", "rows"})
    if export["contract"] != PROJECTION or type(export["rows"]) is not list:
        raise ValueError("unsupported historical projection")
    tenant, project = identifier(export["tenant"]), identifier(export["project"])
    records = {}
    for row in export["rows"]:
        exact_fields(row, {"kind", "id", "tenant", "project", "content", "references"})
        identity = _identity(row["kind"], row["id"])
        if identity in records:
            raise ValueError("duplicate historical row identity")
        if (row["tenant"], row["project"]) != (tenant, project):
            raise ValueError("historical row differs in scope")
        if type(row["content"]) is not dict or not row["content"] or type(row["references"]) is not list:
            raise ValueError("invalid historical row content or references")

        links = set()
        for reference in row["references"]:
            exact_fields(reference, {"kind", "id"})
            target = _identity(reference["kind"], reference["id"])
            if target in links:
                raise ValueError("duplicate historical row reference")
            links.add(target)
        records[identity] = (row["content"], links)

    rows = []
    for identity, (content, links) in records.items():
        if not links <= records.keys():
            raise ValueError("unresolved historical row reference")
        identity_raw = _canonical([PROJECTION, tenant, project, *identity])
        content_raw = _canonical({"content": content, "references": sorted(links)})
        rows.append(HistoricalRow(identity[0], sha256(identity_raw), sha256(content_raw)))
    return HistorySnapshot(tenant, project, export["schema_sha256"], tuple(sorted(rows)))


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
