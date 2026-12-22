"""Stopped-writer recovery using the production SQLite ledger schema."""
from contextlib import closing
import fcntl
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from stage_legacy_collision import collision, inspect_source, json_bytes, prepare_review, recover, stage
from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES


class StoppedCollisionTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.directory / "source.sqlite"
        self.lock = self.directory / "source.sqlite.owner"
        self.lock.touch(mode=0o600)
        self.destination = self.directory / "collision.tar"
        self.scope = ("acme", "accounts", "apr-collision", "challenge-original")
        tenant, project, request, challenge = self.scope
        label = "approval/" + request
        start, end = "2026-12-08T12:00:00Z", "2026-12-08T12:10:00Z"
        policy, fingerprint = "sha256:" + "a" * 64, "sha256:" + "b" * 64
        context = json_bytes({"context": "writ.approval-request-context.v1", "tenant_id": tenant,
                              "project_id": project, "request_id": request, "policy_bundle_sha": policy,
                              "request_fingerprint": fingerprint, "created_at": start, "expires_at": end,
                              "action": {"kind": "repository.publish"}, "action_digest": "sha256:" + "d" * 64,
                              "action_kind": "repository.publish", "agent": None, "capabilities": [],
                              "canonical_resource_id": "repository:acme/accounts/main",
                              "delegation_chain": "unavailable", "required_approvers": 1,
                              "requester": {"issuer": "host", "subject": "requester"}}).decode()
        ctx_digest = "sha256:" + hashlib.sha256(context.encode()).hexdigest()
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            for name in SCHEMA_FILES[:3]:
                db.executescript((SCHEMA_DIR / name).read_text())
            db.execute("INSERT INTO meta VALUES ('ledger_id',?)", ("f" * 32,))
            db.execute("INSERT INTO grants VALUES (?,?,100,0,1,1)", (label, "historical binding"))
            db.execute("INSERT INTO receipts VALUES (?,?,?,?, 'observed_success')",
                       (tenant, "old-receipt", fingerprint, label))
            db.execute("INSERT INTO grant_uses(label,tenant_id,idempotency_key) VALUES (?,?,?)",
                       (label, tenant, "old-receipt"))
            db.execute("INSERT INTO receipt_events (tenant_id,idempotency_key,status,cause) VALUES (?,?,'observed_success','observe')",
                       (tenant, "old-receipt"))
            db.executescript((SCHEMA_DIR / SCHEMA_FILES[-1]).read_text())
            db.execute("INSERT INTO legacy_grants SELECT label,'writ-ledger-5' FROM grants")
            db.execute("INSERT INTO approval_requests VALUES (?,?,?,?,?,?,?, 'pending')",
                       (request, tenant, project, context, ctx_digest, start, end))
            db.execute("""INSERT INTO challenges
               (challenge_id,challenge_digest,ceremony_state,issuer,subject,allowed_credentials,
                operation,verdict,tenant_id,project_id,target_id,context_fingerprint,policy_bundle_sha,
                revision,issued_at,expires_at,idempotency_key,rp_id,origin,status,refusal_code)
                VALUES (?,? ,X'1234','local','approver','["fixture"]','approve','approved',?,?,?,?,?,
                        0,?,?,'ceremony-retry','localhost','http://localhost','refused','GRANT_REF_IN_USE')""",
                       (challenge, "sha256:" + "c" * 64, tenant, project, request, ctx_digest, policy, start, end))
            db.execute("""INSERT INTO approval_events
                (kind,target_id,tenant_id,project_id,at,request_fingerprint,policy_bundle_sha,provenance_version)
                VALUES ('request_created',?,?,?,?,?,?,'writ-provenance-2')""",
                       (request, tenant, project, start, fingerprint, policy))
            db.execute("INSERT INTO audit_refusals(code) VALUES ('GRANT_REF_IN_USE')")
            db.commit()
        self.pin = inspect_source(self.source)["source_rows_sha256"]

    def publish(self):
        return stage(self.source, self.destination, self.pin, *self.scope)

    def test_preserves_native_history_and_replays_the_stage_after_source_resumes(self):
        before = inspect_source(self.source)
        digest = self.publish()
        self.assertEqual(self.publish(), digest)
        self.assertEqual(inspect_source(self.source), before)
        with tarfile.open(self.destination, "r:") as tar:
            copy = self.directory / "native.sqlite"
            copy.write_bytes(tar.extractfile("ledger.sqlite").read())
        self.assertEqual(inspect_source(copy), before)
        with closing(sqlite3.connect(copy)) as db:
            self.assertEqual(collision(db, *self.scope)["refusal_code"], "GRANT_REF_IN_USE")
            self.assertEqual(db.execute("SELECT uses FROM grants").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT idempotency_key FROM grant_uses").fetchone(), ("old-receipt",))
            self.assertEqual(db.execute("SELECT count(*) FROM approval_grants").fetchone(), (0,))
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("INSERT INTO audit_refusals (code) VALUES ('NEW_WRITER')")
            db.commit()
        with self.assertRaisesRegex(ValueError, "commitment"):
            self.publish()
        self.assertEqual(recover(self.destination, self.pin, *self.scope), digest)

    def test_wrong_scope_marker_and_uncommitted_or_mutated_challenges_refuse(self):
        for scope in [("acme", "other", *self.scope[2:]), (*self.scope[:3], "another-challenge")]:
            with self.assertRaises(ValueError):
                stage(self.source, self.destination, self.pin, *scope)
        with closing(sqlite3.connect(self.source)) as db:
            for change in ("DELETE FROM legacy_grants",
                           "UPDATE challenges SET status='issued',refusal_code=NULL",
                           "UPDATE challenges SET refusal_code='OTHER'",
                           "UPDATE challenges SET context_fingerprint='modified'",
                           "UPDATE approval_events SET policy_bundle_sha='modified'",
                           "UPDATE approval_events SET actor_issuer='invented actor'"):
                db.execute(change)
                with self.assertRaises(ValueError):
                    collision(db, *self.scope)
                db.rollback()
        self.assertFalse(self.destination.exists())

    def test_writer_lock_and_ambiguous_identity_refuse(self):
        with self.lock.open("rb") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.publish()
        os.link(self.source, self.directory / "hardlink")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.publish()
        self.assertFalse(self.destination.exists())

    def test_interruption_before_and_after_atomic_publish(self):
        real_link = os.link
        with patch("sqlite_copy_archive.os.link", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.publish()
        self.assertFalse(self.destination.exists())

        def lost_reply(*args, **kwargs):
            real_link(*args, **kwargs)
            raise InterruptedError

        with patch("sqlite_copy_archive.os.link", side_effect=lost_reply):
            with self.assertRaises(InterruptedError):
                self.publish()
        recovered = recover(self.destination, self.pin, *self.scope)
        self.assertEqual(self.publish(), recovered)
        for pin, scope in [("0" * 64, self.scope), (self.pin, ("other", *self.scope[1:]))]:
            with self.assertRaises(ValueError):
                recover(self.destination, pin, *scope)

    def test_prior_unrelated_publication_is_preserved(self):
        self.destination.write_bytes(b"unrelated unpublished candidate")
        self.destination.chmod(0o600)
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.destination.read_bytes(), b"unrelated unpublished candidate")

    def test_modified_stage_bytes_or_receipt_refuse_recovery(self):
        self.publish()
        with self.destination.open("ab") as archive:
            archive.write(b"unexpected trailing bytes")
        with self.assertRaisesRegex(ValueError, "noncanonical"):
            recover(self.destination, self.pin, *self.scope)

    def test_real_process_interruption_and_committed_wal_readback(self):
        writer = """
import fcntl, os, sqlite3, sys
with open(sys.argv[1] + '.owner', 'rb') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    db = sqlite3.connect(sys.argv[1])
    db.execute('PRAGMA wal_autocheckpoint=0')
    db.execute("INSERT INTO audit_refusals(code) VALUES ('WAL_BEFORE_CRASH')")
    db.commit()
    os._exit(91)
"""
        self.assertEqual(subprocess.run([sys.executable, "-B", "-c", writer, str(self.source)]).returncode, 91)
        self.assertGreater(Path(str(self.source) + "-wal").stat().st_size, 32)
        self.pin = inspect_source(self.source)["source_rows_sha256"]
        child = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from stage_legacy_collision import stage
link = os.link
def interrupt(*args, **kwargs):
    if sys.argv[1] == 'after':
        link(*args, **kwargs)
    os._exit(92)
with patch('sqlite_copy_archive.os.link', side_effect=interrupt):
    stage(Path(sys.argv[2]), Path(sys.argv[3]), *sys.argv[4:])
"""
        for point in ("before", "after"):
            interrupted = subprocess.run([sys.executable, "-B", "-c", child, point, str(self.source),
                                          str(self.destination), self.pin, *self.scope], cwd=Path(__file__).parent)
            self.assertEqual(interrupted.returncode, 92)
            self.assertEqual(self.destination.exists(), point == "after")
        command = [sys.executable, "-B", str(Path(__file__).with_name("stage_legacy_collision.py")),
                   "recover", str(self.destination), "--expected-source-rows", self.pin,
                   "--tenant", self.scope[0], "--project", self.scope[1], "--request-id", self.scope[2],
                   "--challenge-id", self.scope[3]]
        expected = hashlib.sha256(self.destination.read_bytes()).hexdigest()
        self.assertEqual(subprocess.check_output(command, text=True).strip(), expected)
        self.assertEqual(self.publish(), expected)

    def test_candidate_publication_recovers_after_process_death_before_and_after_link(self):
        self.publish()
        candidate = self.directory / "candidate.sqlite"
        fresh = "sha256:" + "7" * 64
        child = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from stage_legacy_collision import prepare_review
link = os.link
def interrupt(*args, **kwargs):
    if sys.argv[1] == 'after':
        link(*args, **kwargs)
    os._exit(93)
with patch('sqlite_copy_archive.os.link', side_effect=interrupt):
    prepare_review(Path(sys.argv[2]), Path(sys.argv[3]), *sys.argv[4:])
"""
        for point in ("before", "after"):
            result = subprocess.run([sys.executable, "-B", "-c", child, point, str(self.destination),
                                     str(candidate), self.pin, *self.scope, fresh], cwd=Path(__file__).parent)
            self.assertEqual(result.returncode, 93)
            self.assertEqual(candidate.exists(), point == "after")
        self.assertEqual(candidate.stat().st_nlink, 2)
        def prepare(fingerprint=fresh):
            return prepare_review(self.destination, candidate, self.pin, *self.scope, fingerprint)
        with self.assertRaises(ValueError):
            prepare("sha256:" + "8" * 64)
        self.assertEqual(candidate.stat().st_nlink, 2)
        expected = hashlib.sha256(candidate.read_bytes()).hexdigest()
        self.assertEqual(prepare(), expected)
        self.assertEqual(candidate.stat().st_nlink, 1)
        self.assertEqual(prepare(), expected)
        alias = self.directory / "foreign-alias"
        os.link(candidate, alias)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            prepare()
        self.assertTrue(alias.samefile(candidate))
        alias.unlink()
        with Path(str(candidate) + ".owner").open("rb") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                prepare()
        with closing(sqlite3.connect(candidate)) as db:
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("INSERT INTO audit_refusals(code) VALUES ('AFTER_REVIEW')")
            db.commit()
            with self.assertRaisesRegex(ValueError, "journal state"):
                prepare()
        with self.assertRaises(ValueError):
            prepare()
        with closing(sqlite3.connect(candidate)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM audit_refusals WHERE code='AFTER_REVIEW'").fetchone(), (1,))

    def test_installed_operator_package_stages_recovers_and_prepares_v6(self):
        from assemble_distribution import assemble

        root = Path(__file__).resolve().parents[2]
        reviewed = Path(__file__).with_name("legacy-approval-operator-files.json").read_bytes()
        package = self.directory / "tools.tar"
        assemble(root, reviewed, package)
        installed = self.directory / "installed"
        installed.mkdir()
        with tarfile.open(package, "r:") as tar:
            tar.extractall(installed, filter="data")
        tool = installed / "m12/migration-fixtures/stage_legacy_collision.py"
        scope = ["--expected-source-rows", self.pin, "--tenant", self.scope[0], "--project", self.scope[1],
                 "--request-id", self.scope[2], "--challenge-id", self.scope[3]]
        def run(*args):
            return subprocess.check_output([sys.executable, "-E", "-B", tool, *args, *scope],
                                           cwd=installed, text=True).strip()

        self.assertEqual(run("stage", self.source, self.destination), run("recover", self.destination))
        candidate = self.directory / "candidate.sqlite"
        digest = run("prepare-review", self.destination, candidate, "--successor-fingerprint", "sha256:" + "c" * 64)
        self.assertEqual(hashlib.sha256(candidate.read_bytes()).hexdigest(), digest)
        with closing(sqlite3.connect(candidate)) as db:
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone(),
                             ("writ-ledger-7-collision-review/1",))
            self.assertEqual(db.execute("SELECT count(*) FROM delegation_authorities").fetchone(), (0,))
            self.assertEqual(collision(db, *self.scope)["refusal_code"], "GRANT_REF_IN_USE")

    def test_v7_retains_original_collision_and_every_delegation_table(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript((SCHEMA_DIR / "schema_delegation.sql").read_text())
            db.execute("UPDATE meta SET value='writ-ledger-7' WHERE key='schema_version'")
            db.commit()
        current = inspect_source(self.source)
        self.assertEqual(current["source_revision"], "writ-ledger-7")
        self.assertNotEqual(current["source_rows_sha256"], self.pin)
        self.assertTrue({"delegation_authorities", "delegation_scopes", "delegation_events"}
                        <= current["table_counts"].keys())
        self.pin = current["source_rows_sha256"]
        self.assertEqual(self.publish(), recover(self.destination, self.pin, *self.scope))
