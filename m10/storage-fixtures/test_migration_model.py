"""Synthetic migration compatibility and rollback proof fixtures."""

from dataclasses import replace
import unittest
from unittest.mock import patch

import benchmark_quota
from benchmark_quota import run_workload
from migration_model import (
    AUTHORITATIVE_STREAMS, Inventory, Schema, Stream, WriterAdmissionReadback, inventory_from_rows,
    plan_migration, plan_rollback,
)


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

    def test_cross_dialect_stream_digest_uses_exact_projected_rows(self):
        scope = ("tenant", "project")
        receipt = {"identity": "receipt-1", "scope": list(scope),
                   "payload": {"phase": "unknown-reconcile", "permit": 11}}
        grant = {"identity": "grant-1", "scope": list(scope), "payload": {"used": True}}
        streams = dict.fromkeys(AUTHORITATIVE_STREAMS, []) | {"receipts": [receipt], "grants": [grant]}
        source = inventory_from_rows(scope, SQLITE, streams)
        reversed_receipt = dict(reversed(list(receipt.items())))
        reversed_receipt["payload"] = {"permit": 11, "phase": "unknown-reconcile"}
        target = inventory_from_rows(scope, PG1, streams | {"receipts": [reversed_receipt]})
        self.assertEqual(self.plan(source, target).staged_digest, target.digest)
        self.assertEqual(sum(stream.records for stream in target.streams), 2)

        changed_receipt = receipt | {"payload": {"phase": "confirmed", "permit": 11}}
        changed = inventory_from_rows(scope, PG1, streams | {"receipts": [changed_receipt]})
        with self.assertRaisesRegex(ValueError, "authoritative source"):
            self.plan(source, changed)

    def test_normalized_streams_reject_duplicate_foreign_or_coerced_rows(self):
        scope = ("tenant", "project")
        row = {"identity": "event-1", "scope": list(scope), "payload": {"sequence": 1}}
        other = row | {"identity": "event-2", "payload": {"sequence": 2}}
        empty = dict.fromkeys(AUTHORITATIVE_STREAMS, [])
        one = inventory_from_rows(scope, SQLITE, empty | {"audit": [row, other]})
        two = inventory_from_rows(scope, SQLITE, empty | {"audit": [other, row]})
        self.assertEqual(one, two)
        self.assertNotEqual(one.streams[0].digest, one.streams[2].digest)
        with self.assertRaisesRegex(ValueError, "every authoritative stream"):
            inventory_from_rows(scope, SQLITE, {"audit": [row]})
        with self.assertRaisesRegex(ValueError, "duplicate authoritative identity"):
            inventory_from_rows(scope, SQLITE, empty | {"audit": [row, row]})
        for changed in (
            row | {"scope": ["tenant", "other-project"]},
            row | {"payload": {"sequence": 1.0}},
            row | {"payload": {1: "value"}},
            row | {"identity": "event\0"},
            row | {"payload": {"nested": [{"note": "\ud800"}]}},
            row | {"payload": {"key\0": "value"}},
        ):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "invalid normalized row"):
                inventory_from_rows(scope, SQLITE, empty | {"audit": [changed]})
        with self.assertRaisesRegex(ValueError, "exact scope"):
            inventory_from_rows(("tenant", "\udfff"), SQLITE, empty)
        non_ascii = row | {"identity": "é-1", "payload": {"note": "𐐀"}}
        self.assertEqual(inventory_from_rows(scope, SQLITE, empty | {"audit": [non_ascii]}).streams[1].records, 1)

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

    def test_lost_admission_acknowledgement_requires_durable_discovery(self):
        source = Inventory(("tenant", "project"), SQLITE, STREAMS)
        staged = replace(source, schema=PG1)
        plan = self.plan(source, staged)
        changed = replace(staged, streams=(replace(STREAMS[0], records=1), *STREAMS[1:]))
        for observed in (staged, changed):
            self.assertEqual(plan_rollback(plan, source, observed, current_epoch=3),
                             ("discover-durable-writer-admission",))
        with self.assertRaisesRegex(ValueError, "differ from migration plan"):
            plan_rollback(plan, source, replace(staged, schema=PG2), current_epoch=3)

    def test_rollback_requires_unchanged_inventory_and_blocks_after_writer_admission(self):
        source = Inventory(("tenant", "project"), SQLITE, STREAMS)
        staged = replace(source, schema=PG1)
        plan = self.plan(source, staged)
        absent = WriterAdmissionReadback(source.scope, source.digest, staged.digest, 3, None)
        admitted = replace(absent, admitted_epoch=2)
        self.assertEqual(plan_rollback(plan, source, staged, current_epoch=3, admission=absent)[-1],
                         "request-rollback-review")
        self.assertEqual(plan_rollback(plan, source, staged, current_epoch=3, admission=admitted),
                         ("request-reviewed-write-recovery",))
        changed = replace(staged, streams=(replace(STREAMS[0], records=1), *STREAMS[1:]))
        self.assertEqual(plan_rollback(plan, source, changed, current_epoch=3, admission=admitted),
                         ("request-reviewed-write-recovery",))
        with self.assertRaisesRegex(ValueError, "differ from migration plan"):
            plan_rollback(plan, source, changed, current_epoch=3, admission=absent)
        with self.assertRaisesRegex(ValueError, "differ from migration plan"):
            plan_rollback(plan, source, replace(staged, schema=PG2), current_epoch=3, admission=absent)
        with self.assertRaisesRegex(ValueError, "differs from expected digest"):
            plan_migration(source, staged, expected_source_digest="0" * 64, expected_target_schema=PG1,
                           supported_sources=(SQLITE,), target_runtime_schemas=(PG1,),
                           previous_runtime_schemas=(SQLITE,))

    def test_rollback_rejects_stale_foreign_and_invalid_readbacks(self):
        source = Inventory(("tenant", "project"), SQLITE, STREAMS)
        staged = replace(source, schema=PG1)
        plan = self.plan(source, staged)
        absent = WriterAdmissionReadback(source.scope, source.digest, staged.digest, 3, None)
        for readback in (
            replace(absent, scope=("tenant", "other")),
            replace(absent, source_digest="f" * 64),
            replace(absent, staged_digest="0" * 64),
            replace(absent, observed_epoch=2),
        ):
            with self.subTest(readback=readback), self.assertRaisesRegex(ValueError, "current fence"):
                plan_rollback(plan, source, staged, current_epoch=3, admission=readback)
        for invalid in (True, 0, 4):
            with self.subTest(epoch=invalid), self.assertRaisesRegex(ValueError, "invalid writer admission epoch"):
                plan_rollback(plan, source, staged, current_epoch=3, admission=replace(absent, admitted_epoch=invalid))


class BenchmarkTests(unittest.TestCase):
    def test_workload_reports_declared_operation_mix(self):
        report = run_workload(3)
        self.assertEqual(report["transitions"], 33)
        self.assertEqual(report["outcomes"], {
            "RESERVED": 6, "QUOTA_EXHAUSTED": 3, "COMMIT_UNKNOWN": 6, "FENCED": 3,
            "UNKNOWN_RECONCILE": 3, "CONFIRMED": 3, "RECEIPT_FOUND": 9,
        })
        self.assertEqual(report["profile"], "python-in-memory-serial")
        self.assertEqual(report["workload"], "quota-takeover-readback/1")
        self.assertGreater(report["peak_process_rss_bytes"], 0)
        self.assertGreaterEqual(report["setup_ns"], 0)
        timings = report["latency_by_operation_and_outcome"]
        self.assertEqual(sum(entry["samples"] for entry in timings.values()), report["transitions"])
        self.assertEqual(timings["reserve_with_quota/RESERVED"]["samples"], 6)
        self.assertEqual(timings["recover_pending/FENCED"]["samples"], 3)
        self.assertEqual(timings["recover_ownership/COMMIT_UNKNOWN"]["samples"], 3)
        self.assertEqual(timings["read_receipt/RECEIPT_FOUND"]["samples"], 6)
        self.assertEqual(timings["read_ownership_receipt/RECEIPT_FOUND"]["samples"], 3)
        for entry in timings.values():
            self.assertLessEqual(entry["p50_ns"], entry["p95_ns"])
            self.assertLessEqual(entry["p95_ns"], entry["p99_ns"])

    def test_replay_workload_disambiguates_both_reservation_commit_outcomes(self):
        report = run_workload(3, benchmark_quota.REPLAY_WORKLOAD)
        self.assertEqual(report["workload"], "quota-takeover-readback/2")
        self.assertEqual(report["transitions"], 45)
        self.assertEqual(report["outcomes"], {
            "RESERVED": 3, "RESUMED": 3, "QUOTA_EXHAUSTED": 3, "COMMIT_UNKNOWN": 12, "FENCED": 3,
            "UNKNOWN_RECONCILE": 3, "CONFIRMED": 3, "RECEIPT_ABSENT": 3, "RECEIPT_FOUND": 12,
        })
        self.assertNotEqual(report["input_sha256"], run_workload(3)["input_sha256"])

    def test_workload_digests_reproduce_and_bind_exact_population(self):
        original = run_workload(3)
        repeated = run_workload(3)
        different_population = run_workload(4)
        for field in ("input_sha256", "final_snapshot_sha256"):
            self.assertRegex(original[field], r"^[0-9a-f]{64}$")
            self.assertEqual(original[field], repeated[field])
            self.assertNotEqual(original[field], different_population[field])
        self.assertNotEqual(original["input_sha256"], original["final_snapshot_sha256"])

    def test_workload_refuses_wrong_final_receipt_even_with_correct_quota(self):
        reserve = benchmark_quota.reserve_with_quota

        def incorrect_fingerprint(ledger, epoch, scope, label, key, digest):
            wrong = scope.tenant == "tenant-002" and epoch == 4 and label == "second"
            return reserve(ledger, epoch, scope, label, key, "wrong" if wrong else digest)

        with patch.object(benchmark_quota, "reserve_with_quota", incorrect_fingerprint):
            with self.assertRaisesRegex(RuntimeError, "final grant use or receipt differs"):
                run_workload(3)
