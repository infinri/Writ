"""Export and independently verify a complete scoped management grant-change history."""

import argparse
from copy import copy
from contextlib import closing, contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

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


def owner_page(args, after, through, *, timeout=30):
    request = {"version": "/manage/v1", "operation": "identity.grant-history",
               "scope": {"tenant": args.tenant, "project": args.project}, "after": after}
    if through is not None:
        request["through"] = through
    process = subprocess.run([args.manage, "audit", args.management_db, args.credential],
                             input=encode(request), stdout=subprocess.PIPE, timeout=timeout)
    if process.returncode or len(process.stdout) > MAX_PAGE_BYTES:
        raise ValueError("management refused the grant-history export")
    response = json.loads(process.stdout)
    if response.get("ok") is not True or response.get("version") != "/manage/v1":
        raise ValueError("management did not return the requested page")
    result = response.get("result")
    following, head = validate(result, args.tenant, args.project, after, through)
    return encode(result) + b"\n", following, head


def export(args):
    def write(stream):
        after, through = 0, args.through
        while after is not None:
            raw, after, through = owner_page(args, after, through)
            stream.write(raw)
    return publish_private_archive(args.archive, write)


def encrypted_review(args):
    # The distributed native owner tools share the pinned OpenSSL CMS provider.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m12/migration-fixtures"))
    from recover_local_stores import checked_file, copy_bounded, digest, openssl, require, sync
    from migration_plan import unique_fields

    checked_file(args.profile, 16384)
    raw = args.profile.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == args.profile_sha256, "review profile differs")
    profile = json.loads(raw, object_pairs_hook=unique_fields)
    require(isinstance(profile, dict)
            and profile.keys() == {"contract", "tenant", "project", "generation", "max_bytes", "recipient_sha256"}
            and profile["contract"] == "writ-encrypted-grant-history/1"
            and (profile["tenant"], profile["project"]) == (args.tenant, args.project)
            and type(profile["generation"]) is int and profile["generation"] > 0
            and type(profile["max_bytes"]) is int and 0 < profile["max_bytes"] < 2**63 - 65536
            and isinstance(profile["recipient_sha256"], str)
            and re.fullmatch("[0-9a-f]{64}", profile["recipient_sha256"]), "invalid review profile")
    limit = profile["max_bytes"]
    checked_file(args.recipient, 65536, private=False)
    directory = args.scratch.lstat()
    require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == os.geteuid() and not directory.st_mode & 0o077,
            "private review scratch required")
    header = encode({"profile_sha256":args.profile_sha256}) + b"\n"
    with TemporaryDirectory(dir=args.scratch) as tmp:
        work = Path(tmp)
        cert, opened, cipher = work / "recipient", work / "opened", work / "cipher"
        cert.write_bytes(args.recipient.read_bytes())
        require(digest(cert) == profile["recipient_sha256"], "review recipient differs")
        if args.encrypted_action == "export":
            hashed = hashlib.sha256()
            count = 0
            after, through = 0, args.through
            with opened.open("xb") as out:
                out.write(header)
                while after is not None:
                    page, after, through = owner_page(args, after, through)
                    count += len(page)
                    require(count <= limit, "review export exceeds configured budget")
                    hashed.update(page)
                    out.write(page)
            openssl(["-encrypt", "-binary", "-aes-256-gcm", "-outform", "DER", "-in", opened, "-out", cipher,
                     "-recip", cert, "-keyopt", "rsa_padding_mode:oaep", "-keyopt", "rsa_oaep_md:sha256"])
            # Publish randomized ciphertext only under fresh live Security auditor
            # authority. The receipt also carries the digest of the original history.
            current = Path(os.environ.get("WRIT_MANAGEMENT_IDENTITY_DB", ""))
            require(current.is_absolute(), "missing current management authority")
            prior = current.lstat()
            require(stat.S_ISREG(prior.st_mode), "invalid current management authority")
            directory = args.archive.parent.lstat()
            require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == os.geteuid()
                    and not directory.st_mode & 0o077, "private publication directory required")
            with TemporaryDirectory(dir=args.archive.parent) as staged:
                candidate = Path(staged) / "export.cms"
                with cipher.open("rb") as src, candidate.open("xb") as dst:
                    copy_bounded(src, dst, limit + 65536)
                candidate.chmod(0o600)
                sync(candidate)
                with catalog_read(current, live=True):
                    owner_page(args, 0, through, timeout=5)
                    require(os.path.samestat(prior, current.lstat()) and os.path.samestat(directory, args.archive.parent.lstat()),
                            "review authority or destination changed")
                    os.link(candidate, args.archive)
                    sync(args.archive.parent)
            return {"sha256":hashed.hexdigest(), "cipher_sha256":digest(cipher),
                    "profile_sha256":args.profile_sha256, "through":through}
        checked_file(args.key, 65536)
        checked_file(args.archive, limit + 65536)
        with args.archive.open("rb") as src, cipher.open("xb") as dst:
            copy_bounded(src, dst, limit + 65536)
        require(digest(cipher) == args.cipher_sha256, "ciphertext differs from independent pin")
        openssl(["-decrypt", "-binary", "-inform", "DER", "-in", cipher, "-out", opened, "-recip", cert, "-inkey", args.key])
        with opened.open("rb") as source:
            require(source.read(len(header)) == header and opened.stat().st_size <= len(header) + limit,
                    "decrypted review binding differs")
            if args.encrypted_action == "verify":
                return verify(args, source=source)
            recovered = copy(args)
            recovered.archive = work / "history"
            with recovered.archive.open("xb") as out:
                copy_bounded(source, out, limit)
        return verify_restored(recovered)


@contextmanager
def catalog_read(path, *, live):
    # The serving authority uses rollback journaling to order revocation commits against
    # pinned readers. Its read lock must remain held through the final receipt.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_PAGE_BYTES)
        db.execute("BEGIN")
        if (db.execute("PRAGMA application_id").fetchone() != (1464421681,)
                or db.execute("PRAGMA user_version").fetchone() != (1,)
                or live and db.execute("PRAGMA journal_mode").fetchone()[0] not in ("delete", "truncate", "persist")):
            raise ValueError("incompatible grant-history catalog")
        yield db


def restored_events(db, tenant, project):
    if db.execute("SELECT type FROM main.sqlite_schema WHERE name='credential_audit'").fetchone() != ("table",):
        raise ValueError("invalid restored audit source")
    installations = db.execute("SELECT type FROM main.sqlite_schema WHERE name='installation_grant_sources'").fetchone()
    if installations not in (None, ("table",)):
        raise ValueError("invalid restored installation grant source")
    source = "main.credential_audit a"
    column = "NULL"
    if installations:
        source += " LEFT JOIN main.installation_grant_sources i ON i.seq=a.seq"
        column = "i.installation"
    for seq, at, change, subject, role, installation in db.execute(
            f"SELECT a.seq,a.happened,a.change,a.subject,a.role,{column} FROM {source} "
            "WHERE a.tenant COLLATE BINARY=? AND a.project COLLATE BINARY=? "
            "AND a.change COLLATE BINARY IN ('grant.added','grant.removed') ORDER BY a.seq",
            (tenant, project)):
        event = {"sequence": seq, "at": at, "change": change, "subject": subject, "role": role}
        if installation is not None:
            if role != "installation-admin" or type(installation) is not str or not LABEL.fullmatch(installation):
                raise ValueError("missing restored installation grant identity")
            event["installation"] = installation
        yield event


def staged_recovery(args, recovered):
    if not args.stage_receipt:
        return {}
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from integration_configuration import read_payload
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m12/migration-fixtures"))
    from management_recovery import checkpoint_db
    from migration_plan import unique_fields

    path, expected = args.stage_receipt
    raw = read_payload(path, 4096)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("stage receipt differs from the independently retained digest")
    record = json.loads(raw, object_pairs_hook=unique_fields)
    fields = {"contract", "tenant", "project", "generation", "profile_sha256", "archive_sha256",
              "status", "identity_sha256"}
    if (not isinstance(record, dict) or set(record) != fields
            or record["contract"] != "writ-verified-local-stage/1"
            or record["status"] != "verified offline stage"
            or (record["tenant"], record["project"]) != (args.tenant, args.project)
            or not sequence(record["generation"]) or record["generation"] < 1
            or not all(isinstance(record[k], str) and re.fullmatch("[a-f0-9]{64}", record[k])
                       for k in ("profile_sha256", "archive_sha256", "identity_sha256"))
            or checkpoint_db(recovered) != record["identity_sha256"]):
        raise ValueError("recovered identity store differs from the pinned scoped stage")
    return {"contract": "writ-verified-local-recovery-drill/1", "stage_sha256": expected,
            "archive_sha256": record["archive_sha256"], "profile_sha256": record["profile_sha256"],
            "generation": record["generation"]}


def verify_restored(args):
    """Compare inert recovered history and publish under current scoped authorization."""
    current = Path(os.environ.get("WRIT_MANAGEMENT_IDENTITY_DB", ""))
    if not current.is_absolute():
        raise ValueError("current management authority required")
    paths = [current, args.identity_db.absolute(), Path(args.management_db).absolute()]
    stores = [path.lstat() for path in paths]
    if (any(not stat.S_ISREG(store.st_mode) for store in stores)
            or len({(store.st_dev, store.st_ino) for store in stores}) != len(stores)):
        raise ValueError("distinct regular current and recovered stores required")

    owner_page(args, 0, 0, timeout=5)
    # Scanning inert, locally held recovery data acquires no lock on the live authority.
    with catalog_read(paths[1], live=False) as recovered, os.fdopen(
            os.open(args.archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as archived:
        if not stat.S_ISREG(os.fstat(archived.fileno()).st_mode):
            raise ValueError("regular retained archive required")
        deadline = time.monotonic() + 5
        recovered.set_progress_handler(lambda: time.monotonic() >= deadline, 500)
        events = restored_events(recovered, args.tenant, args.project)
        unbound_installations = 0

        def compare(page):
            nonlocal deadline, unbound_installations
            deadline = time.monotonic() + 5
            for event in page:
                observed = next(events, None)
                if event["role"] == "installation-admin" and "installation" not in event:
                    # v1 commits the change, subject, role, sequence and time only.
                    unbound_installations += 1
                    if observed is not None:
                        observed.pop("installation", None)
                if encode(observed) != encode(event):
                    raise ValueError("restored grant history differs from the retained checkpoint")

        summary = verify(args, compare, source=archived)
        deadline = time.monotonic() + 5
        if next(events, None) is not None:
            raise ValueError("restored grant history extends beyond the retained checkpoint")
        stage = staged_recovery(args, recovered)
        receipt = encode({"contract": "writ-restored-grant-history/1", **summary, **stage,
                          "installation_identity_unrecorded": unbound_installations}) + b"\n"
    # Serialize only the final authorization and receipt with revocation. The bounded
    # receipt is smaller than PIPE_BUF, so a full pipe refuses instead of stalling a writer.
    with catalog_read(current, live=True):
        owner_page(args, 0, 0, timeout=5)
        if any(not os.path.samestat(store, path.lstat()) for store, path in zip(stores, paths)):
            raise ValueError("store changed during grant-history verification")
        output = sys.stdout.fileno()
        blocking = os.get_blocking(output)
        try:
            os.set_blocking(output, False)
            if os.write(output, receipt) != len(receipt):
                raise OSError("incomplete verification receipt")
        finally:
            os.set_blocking(output, blocking)


def verify(args, visit=None, *, source=None):
    if not re.fullmatch(r"[0-9a-f]{64}", args.sha256):
        raise ValueError("invalid independently retained archive digest")
    digest = hashlib.sha256()
    after, through = 0, None
    count = 0
    with (args.archive.open("rb") if source is None else nullcontext(source)) as source:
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
    restored = commands.add_parser("verify-restored", help="verify the selected recovered identity catalog against a retained scoped checkpoint")
    restored.set_defaults(run=verify_restored)
    restored.add_argument("--identity-db", required=True, type=Path)
    restored.add_argument("--stage-receipt", nargs=2, metavar=("RECEIPT", "SHA256"))
    for command in (writer, restored):
        command.add_argument("--manage", default="writ-manage-local")
        command.add_argument("--management-db", required=True)
        command.add_argument("--credential", required=True)
    writer.add_argument("--through", type=int, help="repeat a previously retained scoped high-water mark")
    reader = commands.add_parser("verify")
    reader.set_defaults(run=verify)
    reviewer = commands.add_parser("assignments", help="list scoped assigned roles at the verified review point")
    reviewer.set_defaults(run=assignments)
    for command in (reader, reviewer, restored):
        command.add_argument("--sha256", required=True)
    for command in (writer, reader, reviewer, restored):
        command.add_argument("archive", type=Path)
        command.add_argument("--tenant", required=True)
        command.add_argument("--project", required=True)
    for name in ("export", "verify", "verify-restored"):
        protected = commands.add_parser(name + "-encrypted")
        protected.set_defaults(run=encrypted_review, encrypted_action=name)
        protected.add_argument("archive", type=Path)
        for field in ("tenant", "project", "profile-sha256"):
            protected.add_argument("--" + field, required=True)
        for field in ("profile", "scratch", "recipient"):
            protected.add_argument("--" + field, required=True, type=Path)
        if name != "verify":
            protected.add_argument("--manage", default="writ-manage-local")
            protected.add_argument("--management-db", required=True)
            protected.add_argument("--credential", required=True)
        if name == "export":
            protected.add_argument("--through", type=int)
        else:
            protected.add_argument("--key", required=True, type=Path)
            protected.add_argument("--cipher-sha256", required=True)
            protected.add_argument("--sha256", required=True)
        if name == "verify-restored":
            protected.add_argument("--identity-db", required=True, type=Path)
            protected.add_argument("--stage-receipt", nargs=2, metavar=("RECEIPT", "SHA256"))
    args = parser.parse_args()
    try:
        if not all(LABEL.fullmatch(v) for v in (args.tenant, args.project)):
            raise ValueError("invalid review scope")
        result = args.run(args)
        if result is not None:
            print(result if isinstance(result, str) else json.dumps(result, sort_keys=True))
    except (ValueError, OSError, subprocess.SubprocessError, RecursionError, sqlite3.Error) as exc:
        if args.run is encrypted_review:
            parser.exit(1, "encrypted access review unavailable\n")
        if args.run is verify_restored:
            parser.exit(1, "restored grant history could not be verified\n")
        parser.exit(1, f"access review failed: {exc}\n")
