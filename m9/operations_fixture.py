"""Versioned offline operations configuration and read-only management views."""

from dataclasses import dataclass
from enum import Enum
import json
import re

from backup_fixture import RestorePlan, sha256
from install_fixture import InstallPlan, canonical, plan_recovery
from restore_workflow import RestoreProgress


CONFIG_CONTRACT = "writ-m9-local-config-fixture/1"
VIEW_CONTRACT = "writ-m9-operations-view-fixture/1"
MAX_CONFIG_BYTES = 8192
MAX_AUDIT_EVENTS = 256
MAX_AUDIT_PAGE_SIZE = 64
AUDIT_PAGE_CONTRACT = "writ-m9-audit-page-fixture/1"


class ConfigError(ValueError):
    """Stable diagnostic code without input values."""


@dataclass(frozen=True)
class LocalConfig:
    store_directory: str
    backup_directory: str
    backup_keep: int

    def __post_init__(self):
        store = managed_path(self.store_directory)
        backup = managed_path(self.backup_directory)
        common = min(len(store), len(backup))
        if store[:common] == backup[:common]:
            raise ConfigError("overlapping-managed-directories")
        if type(self.backup_keep) is not int or not 1 <= self.backup_keep <= 365:
            raise ConfigError("invalid-backup-retention")


def unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ConfigError("duplicate-config-field")
        fields[name] = value
    return fields


def managed_path(value):
    if type(value) is not str or len(value) > 240:
        raise ConfigError("invalid-managed-directory")
    parts = tuple(value.split("/"))
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", part) for part in parts):
        raise ConfigError("invalid-managed-directory")
    return parts


def validate_config(raw):
    """Parse a closed, bounded local fixture configuration without side effects."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_CONFIG_BYTES:
        raise ConfigError("invalid-config-size")
    try:
        record = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except ConfigError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ConfigError("invalid-config-json") from None
    if type(record) is not dict or set(record) != {
        "contract", "store_directory", "backup_directory", "backup_keep"
    }:
        raise ConfigError("invalid-config-fields")
    if record["contract"] != CONFIG_CONTRACT:
        raise ConfigError("unsupported-config-contract")
    return LocalConfig(record["store_directory"], record["backup_directory"], record["backup_keep"])


class Status(Enum):
    VERIFIED = "verified"
    UNAVAILABLE = "unavailable"
    PLANNED = "planned"
    COMPLETE = "complete"
    RECONCILIATION_REQUIRED = "reconciliation-required"


class Operation(Enum):
    CONFIG_CHECK = "config-check"
    BACKUP_CHECK = "backup-check"
    RECOVERY_CHECK = "recovery-check"


@dataclass(frozen=True)
class AuditEvent:
    """An offline projection of operational status without free-text payloads."""

    sequence: int
    operation: Operation
    status: Status

    def __post_init__(self):
        if (type(self.sequence) is not int or self.sequence < 1
                or type(self.operation) is not Operation or type(self.status) is not Status):
            raise ValueError("invalid-operations-audit-event")


    def api_payload(self):
        return {"sequence": self.sequence, "operation": self.operation.value, "status": self.status.value}


@dataclass(frozen=True)
class AuditCursor:
    snapshot_sha256: str
    after_sequence: int


@dataclass(frozen=True)
class AuditPage:
    events: tuple[AuditEvent, ...]
    next_cursor: AuditCursor | None

    def api_payload(self):
        cursor = self.next_cursor
        return {
            "contract": AUDIT_PAGE_CONTRACT,
            "events": [event.api_payload() for event in self.events],
            "next_cursor": None if cursor is None else {
                "snapshot_sha256": cursor.snapshot_sha256,
                "after_sequence": cursor.after_sequence,
            },
        }

    def cli_json(self):
        return canonical(self.api_payload()).decode("ascii")


@dataclass(frozen=True)
class OperationsView:
    config: Status
    backup: Status
    recovery: Status
    restore: str
    audit: tuple[AuditEvent, ...]

    def api_payload(self):
        return {
            "contract": VIEW_CONTRACT,
            "config": self.config.value,
            "backup": self.backup.value,
            "recovery": self.recovery.value,
            "restore": self.restore,
            "audit": [event.api_payload() for event in self.audit],
        }

    def cli_json(self):
        return canonical(self.api_payload()).decode("ascii")


def operations_view(config, *, backup=None, recovery=None, restore=None, audit=()):
    """Summarize fixture outcomes without returning paths, scope, digests or package bytes."""
    if type(config) is not LocalConfig:
        raise ValueError("expected validated fixture configuration")
    if backup is not None and type(backup) is not RestorePlan:
        raise ValueError("expected verified fixture restore plan")
    restore_status = Status.UNAVAILABLE.value
    if restore is not None:
        if type(restore) is not RestoreProgress or (backup is not None and backup != restore.backup):
            raise ValueError("restore progress differs from supplied backup")
        backup = restore.backup
        restore_status = restore.phase.value
    backup_status = Status.UNAVAILABLE
    if backup is not None:
        backup_status = Status.VERIFIED
    recovery_status = Status.UNAVAILABLE
    if recovery is not None:
        plan, checkpoint, observed = recovery
        if type(plan) is not InstallPlan:
            raise ValueError("expected fixture install plan")
        if backup is not None and plan.target.scope != (backup.identity.tenant, backup.identity.project):
            raise ValueError("operations inputs differ in scope")
        try:
            steps = plan_recovery(plan, checkpoint, observed)
        except ValueError:
            recovery_status = Status.RECONCILIATION_REQUIRED
        else:
            recovery_status = Status.PLANNED if steps else Status.COMPLETE
    validate_audit(audit)
    return OperationsView(Status.VERIFIED, backup_status, recovery_status, restore_status, audit)


def validate_audit(audit):
    if (type(audit) is not tuple or len(audit) > MAX_AUDIT_EVENTS
            or any(type(event) is not AuditEvent for event in audit)):
        raise ValueError("expected fixture audit events")
    if any(first.sequence >= second.sequence for first, second in zip(audit, audit[1:])):
        raise ValueError("audit events must be in strictly increasing sequence")


def page_audit(view, *, limit, cursor=None):
    """Page an offline audit projection, restarting when its exact contents change."""
    if type(view) is not OperationsView:
        raise ValueError("expected fixture operations view")
    if type(limit) is not int or not 1 <= limit <= MAX_AUDIT_PAGE_SIZE:
        raise ValueError("invalid-audit-page-size")
    events = view.audit
    validate_audit(events)
    snapshot = sha256(canonical([event.api_payload() for event in events]))

    start = 0
    if cursor is not None:
        if type(cursor) is not AuditCursor or type(cursor.after_sequence) is not int:
            raise ValueError("invalid-audit-cursor")
        if cursor.snapshot_sha256 != snapshot:
            raise ValueError("stale-audit-cursor")
        sequence = tuple(event.sequence for event in events)
        if cursor.after_sequence not in sequence[:-1]:
            raise ValueError("invalid-audit-cursor")
        start = sequence.index(cursor.after_sequence) + 1

    page = events[start:start + limit]
    next_cursor = AuditCursor(snapshot, page[-1].sequence) if start + limit < len(events) else None
    return AuditPage(page, next_cursor)
