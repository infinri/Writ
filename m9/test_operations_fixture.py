"""Conventional tests for offline config validation and management views."""

from dataclasses import replace
import json
import unittest

from backup_fixture import inventory, plan_restore, sha256
from install_fixture import Checkpoint, Observation, Phase, plan_install
from operations_fixture import (
    AUDIT_PAGE_CONTRACT, CONFIG_CONTRACT, MAX_AUDIT_EVENTS, MAX_AUDIT_PAGE_SIZE,
    AuditEvent, ConfigError, Operation, Status, operations_view, page_audit, validate_config,
)
from restore_workflow import Destination, preview_restore
from test_install_fixture import FILES, PACKAGE_A, installation


def config_bytes(**changes):
    fields = {
        "contract": CONFIG_CONTRACT,
        "store_directory": "local/private_store",
        "backup_directory": "local/private_backup",
        "backup_keep": 7,
    }
    return json.dumps(fields | changes).encode("utf-8")


class OperationsFixtureTests(unittest.TestCase):
    def test_explicit_local_config(self):
        config = validate_config(config_bytes())
        self.assertEqual(config.backup_keep, 7)
        self.assertEqual(config.backup_directory, "local/private_backup")

    def test_config_errors_are_stable_and_payload_free(self):
        cases = {
            "invalid-config-size": (b"", b" " * 8193, ""),
            "invalid-config-json": (b"\xff", b"!", b"[" * 3000, b"9" * 5000),
            "duplicate-config-field": (b'{"private":"value","private":"again"}',),
            "invalid-config-fields": (b"null", config_bytes(secret="sensitive")),
            "unsupported-config-contract": (config_bytes(contract="other-contract"),),
            "invalid-managed-directory": tuple(config_bytes(store_directory=path) for path in (
                "../private", "/private", "a//private", "a/./private", "a/../private",
                "a\\private", "a/private/", "private:value", None,
            )),
            "overlapping-managed-directories": tuple(config_bytes(backup_directory=path) for path in (
                "local", "local/private_store", "local/private_store/sub",
            )),
            "invalid-backup-retention": tuple(config_bytes(backup_keep=value) for value in (
                0, 366, 6.0, True, "7",
            )),
        }
        for message, inputs in cases.items():
            for raw in inputs:
                with self.subTest(message=message, size=len(raw)), self.assertRaisesRegex(ConfigError, f"^{message}$"):
                    validate_config(raw)

    def test_cli_api_parity_redacts_source_inputs(self):
        target = installation("a", 1, 1, (1,), PACKAGE_A, tenant="private-tenant")
        raw = inventory(target.identity, FILES)
        backup = plan_restore(raw, FILES, expected_identity=target.identity,
                              expected_manifest_sha256=sha256(raw), target_schema_epoch=1)
        plan = plan_install(target, PACKAGE_A,
                            expected_release_manifest_sha256=target.release.manifest_sha256)
        checkpoint = Checkpoint(plan.plan_sha256, Phase.STAGED)
        staged = Observation(target.scope, None, target.release.manifest_sha256, None)
        audit = (AuditEvent(7, Operation.BACKUP_CHECK, Status.VERIFIED),)
        view = operations_view(validate_config(config_bytes()), backup=backup,
                               recovery=(plan, checkpoint, staged), audit=audit)
        cli = view.cli_json()
        self.assertEqual(json.loads(cli), view.api_payload())
        self.assertEqual((view.backup, view.recovery), (Status.VERIFIED, Status.PLANNED))
        self.assertEqual(view.api_payload()["audit"][0]["sequence"], 7)
        for private in ("private", "synthetic", backup.manifest_sha256, plan.plan_sha256, "durable audit"):
            self.assertNotIn(private, cli)

        mismatched = replace(staged, scope=("other", "project"))
        view = operations_view(validate_config(config_bytes()), recovery=(plan, checkpoint, mismatched))
        self.assertEqual((view.backup, view.recovery), (Status.UNAVAILABLE, Status.RECONCILIATION_REQUIRED))

    def test_audit_refuses_unstructured_payload_and_out_of_order_events(self):
        with self.assertRaisesRegex(ValueError, "invalid-operations-audit-event"):
            AuditEvent(1, "raw-command-output", Status.COMPLETE)
        event = AuditEvent(1, Operation.CONFIG_CHECK, Status.VERIFIED)
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            operations_view(validate_config(config_bytes()), audit=(event, event))

    def test_restore_preview_reports_status_without_destination_and_rejects_mixed_scope(self):
        source = installation("a", 1, 1, (1,), PACKAGE_A)
        raw = inventory(source.identity, FILES)
        restore = preview_restore(
            raw, FILES, expected_identity=source.identity, expected_manifest_sha256=sha256(raw),
            destination=Destination(source.scope, "private-staging-target", 1),
        )
        config = validate_config(config_bytes())
        view = operations_view(config, restore=restore)
        self.assertEqual(view.backup, Status.VERIFIED)
        self.assertEqual(view.api_payload()["restore"], "preview")
        self.assertNotIn("private-staging-target", view.cli_json())
        other = installation("a", 1, 1, (1,), PACKAGE_A, tenant="other")
        plan = plan_install(other, PACKAGE_A, expected_release_manifest_sha256=other.release.manifest_sha256)
        with self.assertRaisesRegex(ValueError, "differ in scope"):
            operations_view(config, recovery=(plan, None, None), restore=restore)


    def test_audit_pages_preserve_sparse_order_and_cli_api_parity(self):
        config = validate_config(config_bytes())
        events = tuple(AuditEvent(i * 3 + 1, Operation.BACKUP_CHECK, Status.VERIFIED)
                       for i in range(MAX_AUDIT_EVENTS))
        cursor = None
        received = []
        for _ in range(4):
            page = page_audit(operations_view(config, audit=events), limit=MAX_AUDIT_PAGE_SIZE, cursor=cursor)
            view = page.api_payload()
            self.assertEqual(json.loads(page.cli_json()), view)
            self.assertEqual(view["contract"], AUDIT_PAGE_CONTRACT)
            self.assertEqual(set(view["events"][0]), {"sequence", "operation", "status"})
            self.assertNotIn("private", page.cli_json())
            received.extend(page.events)
            cursor = page.next_cursor
        self.assertEqual(tuple(received), events)
        self.assertIsNone(cursor)
        empty = page_audit(operations_view(config), limit=1)
        self.assertEqual((empty.events, empty.next_cursor), ((), None))

    def test_audit_cursor_refuses_changed_snapshot_and_invalid_boundary(self):
        config = validate_config(config_bytes())
        first = AuditEvent(10, Operation.CONFIG_CHECK, Status.VERIFIED)
        second = AuditEvent(15, Operation.BACKUP_CHECK, Status.VERIFIED)
        view = operations_view(config, audit=(first, second))
        cursor = page_audit(view, limit=1).next_cursor
        for changed in ((first, replace(second, status=Status.UNAVAILABLE)), (first, second, replace(second, sequence=16))):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "stale-audit-cursor"):
                page_audit(operations_view(config, audit=changed), limit=1, cursor=cursor)
        for boundary in (True, 11, 15):
            with self.subTest(boundary=boundary), self.assertRaisesRegex(ValueError, "invalid-audit-cursor"):
                page_audit(view, limit=1, cursor=replace(cursor, after_sequence=boundary))
        for limit in (0, True, MAX_AUDIT_PAGE_SIZE + 1):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "invalid-audit-page-size"):
                page_audit(view, limit=limit)
