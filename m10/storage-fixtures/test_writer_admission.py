"""Exercise writer admission discovery after closing its disposable database."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from migration_model import Inventory, plan_migration, plan_rollback
from test_migration_model import PG1, SQLITE, STREAMS
from writer_admission import WriterAdmission, WriterAdmissionConflict


class WriterAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.source = Inventory(("tenant", "project"), SQLITE, STREAMS)
        self.staged = replace(self.source, schema=PG1)
        self.plan = self.plan_for(self.source, self.staged)
        self.ledger = WriterAdmission(self.plan, self.source, self.staged)
        self.path = Path(self.enterContext(TemporaryDirectory())) / "staged.sqlite"

    def plan_for(self, source, staged):
        return plan_migration(
            source, staged, expected_source_digest=source.digest, expected_target_schema=PG1,
            supported_sources=(SQLITE,), target_runtime_schemas=(PG1,),
            previous_runtime_schemas=(SQLITE,),
        )

    def rollback(self, readback):
        return plan_rollback(
            self.plan, self.source, self.staged, current_epoch=readback.observed_epoch,
            admission=readback,
        )

    def test_reopen_recovers_admission_even_after_fence_advances(self):
        with closing(sqlite3.connect(self.path)) as sql:
            absent = self.ledger.initialize(sql, 1)
            self.assertEqual(self.rollback(absent)[-1], "request-rollback-review")
            self.ledger.record_admission(sql, 1)
            self.ledger.advance_fence(sql, 1)
        with closing(sqlite3.connect(self.path)) as sql:
            with self.assertRaisesRegex(WriterAdmissionConflict, "migration or fence"):
                self.ledger.read(sql, 1)
            with self.assertRaises(WriterAdmissionConflict):
                self.ledger.record_admission(sql, 1)
            committed = self.ledger.read(sql, 2)
            self.assertEqual(committed.admitted_epoch, 1)
            self.assertEqual(self.ledger.record_admission(sql, 2), committed)
        self.assertEqual(self.rollback(committed), ("request-reviewed-write-recovery",))

    def test_failed_admission_keeps_the_durable_absence_observable(self):
        with closing(sqlite3.connect(self.path)) as sql:
            absent = self.ledger.initialize(sql, 3)
            sql.executescript("""
                CREATE TRIGGER block_admission BEFORE UPDATE OF admitted_epoch
                ON fixture_writer_admission BEGIN SELECT RAISE(IGNORE); END;
            """)
            with self.assertRaisesRegex(WriterAdmissionConflict, "did not persist"):
                self.ledger.record_admission(sql, 3)
            self.assertEqual(self.ledger.read(sql, 3), absent)
            sql.execute("DROP TRIGGER block_admission")
            self.assertEqual(self.ledger.record_admission(sql, 3).admitted_epoch, 3)

    def test_readback_rejects_a_different_migration_at_the_same_fence(self):
        other_source = replace(self.source, scope=("tenant", "other"))
        other_staged = replace(self.staged, scope=other_source.scope)
        other = WriterAdmission(self.plan_for(other_source, other_staged), other_source, other_staged)
        with closing(sqlite3.connect(self.path)) as sql:
            self.ledger.initialize(sql, 2)
            with self.assertRaisesRegex(WriterAdmissionConflict, "migration or fence"):
                other.read(sql, 2)
            with self.assertRaises(WriterAdmissionConflict):
                other.read_current(sql)
            with self.assertRaises(WriterAdmissionConflict):
                other.record_admission(sql, 2)
            self.assertIsNone(self.ledger.read(sql, 2).admitted_epoch)

    def test_recover_fence_after_lost_reply_and_rolled_back_advance(self):
        with closing(sqlite3.connect(self.path)) as sql:
            self.ledger.initialize(sql, 4)
            self.ledger.record_admission(sql, 4)
            self.ledger.advance_fence(sql, 4)
        with closing(sqlite3.connect(self.path)) as sql:
            current = self.ledger.read_current(sql)
            self.assertEqual((current.observed_epoch, current.admitted_epoch), (5, 4))
            sql.executescript("""
                CREATE TRIGGER block_fence BEFORE UPDATE OF epoch
                ON fixture_writer_admission BEGIN SELECT RAISE(IGNORE); END;
            """)
            with self.assertRaises(WriterAdmissionConflict):
                self.ledger.advance_fence(sql, 5)
        with closing(sqlite3.connect(self.path)) as sql:
            self.assertEqual(self.ledger.read_current(sql), current)
            self.assertEqual(self.rollback(current), ("request-reviewed-write-recovery",))
