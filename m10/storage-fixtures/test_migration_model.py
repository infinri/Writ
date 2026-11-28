"""Synthetic migration compatibility and rollback proof fixtures."""

from dataclasses import replace
import unittest

from benchmark_quota import run_workload
from migration_model import AUTHORITATIVE_STREAMS, Inventory, Schema, Stream, plan_migration, plan_rollback


SQLITE = Schema("sqlite", 6, "a" * 64)
PG1 = Schema("postgresql", 1, "b" * 64)
PG2 = Schema("postgresql", 2, "c" * 64)
STREAMS = tuple(Stream(name, index, f"{index:064x}") for index, name in enumerate(AUTHORITATIVE_STREAMS))


class MigrationModelTests(unittest.TestCase):
    def plan(self, source, staged, *, prior=None):
        return plan_migration(
            source, staged, expected_source_digest=source.digest, expected_target_schema=staged.schema,
            supported_sources=(SQLITE, PG1), target_runtime_schemas=(PG1, PG2),
            previous_runtime_schemas=(SQLITE, PG1, PG2) if prior is None else prior,
        )

    def test_cross_dialect_reconciliation_checks_every_stream_and_exact_scope(self):
        source = Inventory(("tenant", "project"), SQLITE, STREAMS)
        staged = replace(source, schema=PG1)
        self.assertEqual(self.plan(source, staged).steps[0], "verify-staged-cross-dialect-conversion")
        self.assertEqual(self.plan(source, staged, prior=(SQLITE,)), self.plan(source, staged))
        for offset, stream in enumerate(STREAMS):
            different = replace(stream, digest="f" * 64)
            changed = replace(staged, streams=STREAMS[:offset] + (different,) + STREAMS[offset + 1:])
            with self.subTest(stream=stream.name), self.assertRaisesRegex(ValueError, "authoritative source"):
                self.plan(source, changed)
        with self.assertRaisesRegex(ValueError, "authoritative source"):
            self.plan(source, replace(staged, scope=("tenant", "other")))
        with self.assertRaisesRegex(ValueError, "authoritative streams"):
            replace(staged, streams=STREAMS[1:])

    def test_same_store_requires_exact_compatible_schema_expansion(self):
        source = Inventory(("tenant", "project"), PG1, STREAMS)
        staged = replace(source, schema=PG2)
        self.assertEqual(self.plan(source, staged).steps[0], "verify-compatible-schema-expansion")
        with self.assertRaisesRegex(ValueError, "dual-compatible"):
            self.plan(source, staged, prior=(PG1,))
        with self.assertRaisesRegex(ValueError, "dual-compatible"):
            self.plan(source, source)
        altered_source = replace(source, schema=replace(PG1, fingerprint="f" * 64))
        with self.assertRaisesRegex(ValueError, "schemas or runtimes"):
            self.plan(altered_source, staged)

    def test_rollback_requires_unchanged_inventory_and_blocks_after_writer_admission(self):
        source = Inventory(("tenant", "project"), SQLITE, STREAMS)
        staged = replace(source, schema=PG1)
        plan = self.plan(source, staged)
        self.assertEqual(plan_rollback(plan, source, staged, target_writer_admitted=False)[-1],
                         "request-rollback-review")
        self.assertEqual(plan_rollback(plan, source, staged, target_writer_admitted=True),
                         ("request-reviewed-write-recovery",))
        changed = replace(staged, streams=(replace(STREAMS[0], records=1), *STREAMS[1:]))
        self.assertEqual(plan_rollback(plan, source, changed, target_writer_admitted=True),
                         ("request-reviewed-write-recovery",))
        with self.assertRaisesRegex(ValueError, "differ from migration plan"):
            plan_rollback(plan, source, changed, target_writer_admitted=False)
        with self.assertRaisesRegex(ValueError, "differ from migration plan"):
            plan_rollback(plan, source, replace(staged, schema=PG2), target_writer_admitted=False)
        with self.assertRaisesRegex(ValueError, "differs from expected digest"):
            plan_migration(source, staged, expected_source_digest="0" * 64, expected_target_schema=PG1,
                           supported_sources=(SQLITE,), target_runtime_schemas=(PG1,),
                           previous_runtime_schemas=(SQLITE,))


class BenchmarkTests(unittest.TestCase):
    def test_workload_reports_declared_operation_mix(self):
        report = run_workload(3)
        self.assertEqual(report["transitions"], 21)
        self.assertEqual(report["outcomes"], {
            "RESERVED": 6, "QUOTA_EXHAUSTED": 3, "COMMIT_UNKNOWN": 3, "FENCED": 3,
            "UNKNOWN_RECONCILE": 3, "CONFIRMED": 3,
        })
        self.assertEqual(report["profile"], "python-in-memory-serial")
