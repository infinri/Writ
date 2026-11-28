"""Check the independent evidence bindings used by the broker crash scenario."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import broker_crash


class BrokerCrashTest(unittest.TestCase):
    def test_ledger_evidence_binds_permit_and_event_history_to_tenant_and_request(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "ledger.db"
            with closing(sqlite3.connect(database)) as connection:
                connection.executescript("""
                    CREATE TABLE receipts (tenant_id, idempotency_key, fingerprint, status);
                    CREATE TABLE receipt_permits (tenant_id, idempotency_key, permit_number);
                    CREATE TABLE receipt_events (seq, tenant_id, idempotency_key, status, cause);
                    CREATE TABLE counters (name, value);
                    INSERT INTO receipts VALUES ('trusted', 'request', 'fp', 'dispatched'),
                                                ('other', 'request', 'wrong', 'observed_success');
                    INSERT INTO receipt_permits VALUES ('trusted', 'request', 7), ('other', 'request', 6);
                    INSERT INTO receipt_events VALUES
                        (1, 'trusted', 'request', 'reserved', 'reserve'),
                        (2, 'other', 'request', 'observed_success', 'observe'),
                        (3, 'trusted', 'request', 'dispatched', 'dispatch');
                    INSERT INTO counters VALUES ('next_permit', 7);
                """)
            self.assertEqual(broker_crash.ledger_evidence(database, "trusted", "request"), (
                (7, "fp", "dispatched"), [("reserved", "reserve"), ("dispatched", "dispatch")], 7,
            ))
            self.assertIsNone(broker_crash.ledger_evidence(database, "unbound", "request"))

    def test_scoped_key_uses_the_peer_uid_and_project(self):
        key = broker_crash.scoped_idempotency_key(1337, "tenant", "project", "client-1")
        self.assertEqual(key, "sha256:81331c486f9bdad017a015ab037c1dc8326b1779c535aab1662ca042f2776097")
        self.assertNotEqual(key, broker_crash.scoped_idempotency_key(1338, "tenant", "project", "client-1"))
        self.assertNotEqual(key, broker_crash.scoped_idempotency_key(1337, "tenant", "other", "client-1"))

    def test_signal_precondition_requires_exact_launcher_log_and_job_cgroup_members(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source" / "run-permit-7"
            source.mkdir(parents=True)
            group = root / "slice" / "writ-job-launcher@123.service"
            (group / "job").mkdir(parents=True)
            with (patch.object(broker_crash, "RUN_ROOT", source.parent),
                  patch.object(broker_crash, "SLICE", group.parent),
                  patch.object(broker_crash, "JOBS", root / "jobs"),
                  patch.object(broker_crash, "populated", return_value=True),
                  patch.object(broker_crash, "job_canary", return_value=True),
                  patch.object(broker_crash, "child_identities", return_value={41: (), 42: ()}) as children,
                  patch.object(broker_crash, "unit_log") as journal):
                journal.return_value = ["writ-job-launcher: pre-gate verified: job permit-70 direct 41 sandbox child 42"]
                self.assertIsNone(broker_crash.active_job("permit-7", "cursor"))
                journal.return_value = ["writ-job-launcher: pre-gate verified: job permit-7 direct 41 sandbox child 42"]
                self.assertEqual(broker_crash.active_job("permit-7", "cursor"),
                                 (group, root / "jobs" / "job-123", source, (41, 42)))
                journal.assert_called_with("cursor", group.name)
                children.return_value = {41: ()}
                self.assertIsNone(broker_crash.active_job("permit-7", "cursor"))
