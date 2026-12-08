"""Resolve eligibility from the configured retention owner and each independently pinned data owner."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import time


class Unavailable(Exception):
    pass


def snapshot(stack, config):
    if not config:
        raise Unavailable()
    path, identity, generation = config
    path = Path(path)
    if not path.is_absolute() or not path.is_file() or path.is_symlink():
        raise Unavailable()
    db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)))
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("BEGIN")
    if (db.execute("PRAGMA application_id").fetchone() != (0x57504431,)
            or db.execute("PRAGMA user_version").fetchone() != (1,)
            or db.execute("PRAGMA journal_mode").fetchone()[0] not in ("delete", "truncate", "persist")):
        raise Unavailable()
    row = db.execute("SELECT head FROM project_authority WHERE single=1 AND identity=? AND generation=?",
                     (identity, generation)).fetchone()
    if not row:
        raise Unavailable()
    return db, row[0]


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", value) is not None


def assess(stack, authorities, tenant, project):
    """Pin all readers through the archive owner's commit, including denial and missing coverage."""
    now = int(time.time())
    report = {"eligible": False, "policy": None, "owners": [], "reason": "policy unavailable"}
    try:
        db, head = snapshot(stack, authorities.get("retention"))
        binding = (tenant, project, head)
        policy = db.execute("""SELECT policy_digest,complete,legal_hold,eligible_at,valid_from,expires
            FROM project_retention WHERE tenant=? AND project=? AND head=?""", binding).fetchone()
        if not policy or not valid_digest(policy[0]) or not policy[4] <= now < policy[5]:
            return report
        report.update(policy=policy[0], head=head, eligible_at=policy[3], valid_until=policy[5])
        if not policy[1] or policy[2] or now < policy[3]:
            report["reason"] = "incomplete inventory" if not policy[1] else "legal hold" if policy[2] else "retention period"
            return report
        rows = db.execute("""SELECT owner,generation,class FROM project_owner_roster
            WHERE tenant=? AND project=? AND head=? ORDER BY owner,class LIMIT 65""", binding).fetchall()
        if not 0 < len(rows) <= 64 or not any(kind == "security-audit" for _, _, kind in rows):
            report["reason"] = "incomplete owner roster"
            return report
        opened = {}
        for owner, generation, kind in rows:
            detail = {"owner": owner, "generation": generation, "class": kind, "eligible": False}
            report["owners"].append(detail)
            config = authorities.get(("disposition", owner))
            if not config or config[2] != generation:
                continue
            if owner not in opened:
                opened[owner] = snapshot(stack, config)
            source, owner_head = opened[owner]
            row = source.execute("""SELECT outcome, held, open_reference, eligible_at, valid_from, expires, evidence_digest
                FROM project_data_disposition WHERE tenant=? AND project=? AND head=? AND class=? AND policy_digest=?""",
                (tenant, project, owner_head, kind, policy[0])).fetchone()
            if not row or not valid_digest(row[6]) or not row[4] <= now < row[5]:
                continue
            outcome, held, referenced, eligible_at, _, expires, evidence = row
            # Security audit and independent retention continue after directory deletion.
            # Content/media require actual erasure or authoritative absence.
            allowed = {"erased", "no-data"} if kind in ("knowledge-memory", "backup-media") else {
                "preserved-by-owner", "erased", "no-data"}
            if kind == "security-audit":
                allowed = {"preserved-by-owner"}
            detail.update(head=owner_head, outcome=outcome, evidence=evidence, held=bool(held),
                          open_reference=bool(referenced), eligible_at=eligible_at)
            detail["eligible"] = outcome in allowed and not held and not referenced and eligible_at <= now
            report["valid_until"] = min(expires, report["valid_until"])
        report["eligible"] = all(item["eligible"] for item in report["owners"])
        report["reason"] = "eligible" if report["eligible"] else "owner disposition outstanding"
    except (sqlite3.Error, OSError, Unavailable):
        report["reason"] = "authority unavailable"
    return report
