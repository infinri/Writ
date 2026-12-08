"""Export and independently verify a complete scoped management grant-change history."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m10/storage-fixtures"))
from sqlite_copy_archive import publish_private_archive

MAX_PAGE_BYTES = 128 * 1024
MAX_SEQUENCE = 2**53 - 1
LABEL = re.compile(r"[a-zA-Z0-9_.-]{1,64}")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def sequence(value):
    return type(value) is int and 0 <= value <= MAX_SEQUENCE


def validate(result, tenant, project, after, through):
    if type(result) is not dict or result.keys() != {"page", "page_digest"}:
        raise ValueError("invalid access review page")
    page = result["page"]
    if (type(page) is not dict or page.keys() != {
            "contract", "tenant", "project", "after", "through", "events", "next_after"}
            or page["contract"] not in ("writ-scoped-grant-history/1", "writ-scoped-grant-history/2")
            or (page["tenant"], page["project"]) != (tenant, project)
            or not sequence(page["after"]) or page["after"] != after
            or not sequence(page["through"]) or page["through"] < after
            or (through is not None and page["through"] != through)
            or result["page_digest"] != "sha256:" + hashlib.sha256(encode(page)).hexdigest()):
        raise ValueError("access review page binding differs")
    events = page["events"]
    if type(events) is not list or len(events) > 100:
        raise ValueError("invalid access review page size")
    last = after
    for event in events:
        fields = {"at", "sequence", "change", "subject", "role"}
        if (type(event) is dict and page["contract"] == "writ-scoped-grant-history/2"
                and event.get("role") == "installation-admin"):
            fields.add("installation")
            if type(event.get("installation")) is not str or not LABEL.fullmatch(event["installation"]):
                raise ValueError("installation grant has no valid installation identity")
        if (type(event) is not dict or event.keys() != fields
                or not sequence(event["at"]) or not sequence(event["sequence"])
                or not last < event["sequence"] <= page["through"]
                or event["change"] not in ("grant.added", "grant.removed")
                or any(type(event[k]) is not str or not LABEL.fullmatch(event[k]) for k in ("subject", "role"))):
            raise ValueError("invalid scoped change in access review")
        last = event["sequence"]
    following = page["next_after"]
    if following is None:
        if last != page["through"]:
            raise ValueError("access review ends before the recorded head")
    elif len(events) != 100 or not sequence(following) or following != last or last >= page["through"]:
        raise ValueError("invalid access review continuation")
    return following, page["through"]


def export(args):
    command = [args.manage, "audit", args.management_db, args.credential]
    def write(stream):
        after, through = 0, args.through
        while after is not None:
            request = {"version": "/manage/v1", "operation": "identity.grant-history",
                       "scope": {"tenant": args.tenant, "project": args.project}, "after": after}
            if through is not None:
                request["through"] = through
            process = subprocess.run(command, input=encode(request), stdout=subprocess.PIPE, timeout=30)
            if process.returncode or len(process.stdout) > MAX_PAGE_BYTES:
                raise ValueError("management refused the grant-history export")
            response = json.loads(process.stdout)
            if response.get("ok") is not True or response.get("version") != "/manage/v1":
                raise ValueError("management did not return the requested page")
            result = response.get("result")
            after, through = validate(result, args.tenant, args.project, after, through)
            stream.write(encode(result) + b"\n")
    return publish_private_archive(args.archive, write)


def verify(args, visit=None):
    if not re.fullmatch(r"[0-9a-f]{64}", args.sha256):
        raise ValueError("invalid independently retained archive digest")
    digest = hashlib.sha256()
    after, through = 0, None
    count = 0
    with args.archive.open("rb") as source:
        while after is not None:
            raw = source.readline(MAX_PAGE_BYTES + 1)
            if not raw.endswith(b"\n") or len(raw) > MAX_PAGE_BYTES:
                raise ValueError("missing or oversized page in access review")
            result = json.loads(raw)
            if raw != encode(result) + b"\n":
                raise ValueError("noncanonical access review")
            after, through = validate(result, args.tenant, args.project, after, through)
            digest.update(raw)
            events = result["page"]["events"]
            if visit is not None:
                visit(events)
            count += len(events)
        if source.read(1) or digest.hexdigest() != args.sha256:
            raise ValueError("archive differs from the independently retained commitment")
    return {"events": count, "through": through, "tenant": args.tenant, "project": args.project,
            "sha256": digest.hexdigest()}


def assignments(args):
    """Present assigned roles as of a verified export for the accountable reviewer."""
    # A temporary, private SQLite database bounds memory with large review histories.
    with closing(sqlite3.connect("")) as db:
        db.execute("""CREATE TABLE assignment (
            subject TEXT, role TEXT, installation TEXT, sequence INTEGER, at INTEGER,
            PRIMARY KEY (subject, role, installation)) WITHOUT ROWID""")

        def apply(events):
            for event in events:
                if event["role"] == "installation-admin" and "installation" not in event:
                    raise ValueError("historical installation grant lacks the identity required for a roster")
                key = (event["subject"], event["role"], event.get("installation", ""))
                if event["change"] == "grant.added":
                    db.execute("INSERT OR REPLACE INTO assignment VALUES (?, ?, ?, ?, ?)",
                               (*key, event["sequence"], event["at"]))
                else:
                    db.execute("DELETE FROM assignment WHERE subject=? AND role=? AND installation=?", key)

        summary = verify(args, apply)
        # Emit only after verifying every page, scope and independently retained digest.
        scoped_installations = db.execute("SELECT EXISTS(SELECT 1 FROM assignment WHERE installation != '')").fetchone()[0]
        contract = "writ-access-review-assignments/2" if scoped_installations else "writ-access-review-assignments/1"
        print(json.dumps({"contract": contract, **summary}, sort_keys=True))
        for subject, role, installation, sequence_id, at in db.execute(
                "SELECT subject, role, installation, sequence, at FROM assignment ORDER BY subject, role, installation"):
            row = {"subject": subject, "role": role, "granted_at": at, "grant_sequence": sequence_id}
            if installation:
                row["installation"] = installation
            print(json.dumps(row, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    writer = commands.add_parser("export")
    writer.set_defaults(run=export)
    writer.add_argument("--manage", default="writ-manage-local")
    writer.add_argument("--management-db", required=True)
    writer.add_argument("--credential", required=True)
    writer.add_argument("--through", type=int, help="repeat a previously retained scoped high-water mark")
    reader = commands.add_parser("verify")
    reader.set_defaults(run=verify)
    reviewer = commands.add_parser("assignments", help="list scoped assigned roles at the verified review point")
    reviewer.set_defaults(run=assignments)
    for command in (reader, reviewer):
        command.add_argument("--sha256", required=True)
    for command in (writer, reader, reviewer):
        command.add_argument("archive", type=Path)
        command.add_argument("--tenant", required=True)
        command.add_argument("--project", required=True)
    args = parser.parse_args()
    try:
        if not all(LABEL.fullmatch(v) for v in (args.tenant, args.project)):
            raise ValueError("invalid review scope")
        result = args.run(args)
        if result is not None:
            print(result if isinstance(result, str) else json.dumps(result, sort_keys=True))
    except (ValueError, OSError, subprocess.SubprocessError, RecursionError, sqlite3.Error) as exc:
        parser.exit(1, f"access review failed: {exc}\n")
