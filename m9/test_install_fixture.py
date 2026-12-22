from dataclasses import replace
from unittest import TestCase

from backup_fixture import BackupIdentity, inventory, sha256
from install_fixture import Checkpoint, Installation, Observation, Phase, Release, plan_install, plan_recovery


PACKAGE_A = b"synthetic prior release"
PACKAGE_B = b"synthetic candidate release"
FILES = {"audit.jsonl": b"durable audit", "ledger.sqlite": b"receipts", "snapshots.sqlite": b"snapshots"}


def installation(revision, generation, epoch, compatibility, package, *, tenant="tenant", project="project"):
    identity = BackupIdentity(tenant, project, revision * 40, generation, epoch)
    release = Release(identity.source_revision, generation, sha256(package), compatibility)
    return Installation(identity, release)


class InstallFixtureTest(TestCase):
    def setUp(self):
        self.current = installation("a", 6, 1, (1, 2), PACKAGE_A)
        self.target = installation("b", 7, 2, (1, 2), PACKAGE_B)
        self.backup = inventory(self.current.identity, FILES)

    def update(self, *, current=None, target=None, package=PACKAGE_B, backup_files=None):
        current = self.current if current is None else current
        target = self.target if target is None else target
        return plan_install(
            target, package, expected_release_manifest_sha256=target.release.manifest_sha256,
            current=current, backup_raw=self.backup, backup_files=FILES if backup_files is None else backup_files,
            expected_backup_manifest_sha256=sha256(self.backup),
        )

    def observed(self, *, active=None, staged=None, epoch=None, scope=None):
        return Observation(self.target.scope if scope is None else scope,
                           None if active is None else active.release.manifest_sha256,
                           None if staged is None else staged.release.manifest_sha256, epoch)

    def recover(self, plan, phase, observed):
        return plan_recovery(plan, Checkpoint(plan.plan_sha256, phase), observed)

    def test_release_pin_and_package_are_both_required(self):
        with self.assertRaisesRegex(ValueError, "differs"):
            plan_install(self.target, PACKAGE_B, expected_release_manifest_sha256="c" * 64)
        with self.assertRaisesRegex(ValueError, "differs"):
            self.update(package=PACKAGE_B + b"changed")

    def test_update_requires_pre_update_backup_and_dual_compatibility(self):
        plan = self.update()
        self.assertEqual(plan.backup_manifest_sha256, sha256(self.backup))
        self.assertEqual(plan.steps, (
            "verify-pre-update-backup", "stage-release", "prepare-compatible-schema",
            "verify-compatible-schema", "activate-release", "verify-active-release", "record-completion",
        ))
        with self.assertRaisesRegex(ValueError, "requires the exact"):
            plan_install(self.target, PACKAGE_B, expected_release_manifest_sha256=self.target.release.manifest_sha256,
                         current=self.current)
        with self.assertRaisesRegex(ValueError, "stored bytes"):
            self.update(backup_files=FILES | {"audit.jsonl": b"corrupt"})
        for unsupported in (
            installation("b", 7, 2, (2,), PACKAGE_B),
            installation("b", 7, 3, (1, 3), PACKAGE_B),
        ):
            with self.subTest(unsupported=unsupported), self.assertRaisesRegex(ValueError, "dual release"):
                self.update(target=unsupported)

    def test_update_is_exact_scope_and_generation_bound(self):
        for target in (
            installation("b", 7, 2, (1, 2), PACKAGE_B, tenant="other"),
            installation("b", 7, 2, (1, 2), PACKAGE_B, project="other"),
        ):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "scope differs"):
                self.update(target=target)
        stale = installation("b", 6, 2, (1, 2), PACKAGE_B)
        with self.assertRaisesRegex(ValueError, "must advance"):
            self.update(target=stale)

    def test_code_only_update_and_already_installed_retry_are_deterministic(self):
        target = installation("b", 7, 1, (1, 2), PACKAGE_B)
        self.assertEqual(self.update(target=target), self.update(target=target))
        self.assertEqual(self.update(target=target).steps, (
            "verify-pre-update-backup", "stage-release", "activate-release",
            "verify-active-release", "record-completion",
        ))
        plan = plan_install(self.target, PACKAGE_B, expected_release_manifest_sha256=self.target.release.manifest_sha256,
                            current=self.target)
        self.assertEqual(plan.steps, ())
        self.assertEqual(self.recover(plan, Phase.COMPLETED, self.observed(active=self.target, epoch=2)), ())
        with self.assertRaisesRegex(ValueError, "no pending stages"):
            self.recover(plan, Phase.ACTIVATED, self.observed(active=self.target, staged=self.target, epoch=2))
        with self.assertRaisesRegex(ValueError, "no store-ready"):
            self.recover(self.update(target=target), Phase.STORE_READY,
                         self.observed(active=self.current, staged=target, epoch=1))

    def test_interrupted_update_preserves_durable_state_at_each_checkpoint(self):
        plan = self.update()
        cases = {
            Phase.STAGED: (self.observed(active=self.current, staged=self.target, epoch=1),
                           ("discard-staged-release",)),
            Phase.STORE_READY: (self.observed(active=self.current, staged=self.target, epoch=2),
                                ("preserve-store", "discard-staged-release")),
            Phase.ACTIVATED: (
                self.observed(active=self.target, staged=self.target, epoch=2),
                ("quiesce-release", "verify-previous-runtime-compatibility",
                 "reactivate-previous-release", "preserve-store", "discard-staged-release"),
            ),
            Phase.COMPLETED: (self.observed(active=self.target, epoch=2), ()),
        }
        for phase, (observed, expected) in cases.items():
            with self.subTest(phase=phase):
                self.assertEqual(self.recover(plan, phase, observed), expected)
                self.assertEqual(self.recover(plan, phase, observed), expected)

    def test_progress_record_cannot_overrule_mismatched_inventory(self):
        plan = self.update()
        observed = self.observed(active=self.target, staged=self.target, epoch=2)
        cases = (
            (Phase.STORE_READY, observed),
            (Phase.ACTIVATED, replace(observed, staged_manifest_sha256=None)),
            (Phase.ACTIVATED, replace(observed, schema_epoch=1)),
            (Phase.ACTIVATED, replace(observed, active_manifest_sha256="c" * 64)),
            (Phase.ACTIVATED, replace(observed, scope=("tenant", "other"))),
        )
        for phase, snapshot in cases:
            with self.subTest(phase=phase, snapshot=snapshot), self.assertRaisesRegex(ValueError, "inventory disagree"):
                self.recover(plan, phase, snapshot)

    def test_active_checkpoint_cannot_be_replayed_with_a_different_prior_release(self):
        original = self.update()
        prior = installation("c", 5, 1, (1, 2), PACKAGE_A)
        backup = inventory(prior.identity, FILES)
        alternate = plan_install(
            self.target, PACKAGE_B, expected_release_manifest_sha256=self.target.release.manifest_sha256,
            current=prior, backup_raw=backup, backup_files=FILES, expected_backup_manifest_sha256=sha256(backup),
        )
        observed = self.observed(active=self.target, staged=self.target, epoch=2)
        checkpoint = Checkpoint(original.plan_sha256, Phase.ACTIVATED)
        self.assertIn("reactivate-previous-release", plan_recovery(original, checkpoint, observed))
        with self.assertRaisesRegex(ValueError, "exact install plan"):
            plan_recovery(alternate, checkpoint, observed)

    def test_interrupted_fresh_install_keeps_the_initialized_store(self):
        plan = plan_install(self.target, PACKAGE_B, expected_release_manifest_sha256=self.target.release.manifest_sha256)
        self.assertIn("initialize-empty-store", plan.steps)
        actions = self.recover(plan, Phase.ACTIVATED, self.observed(active=self.target, staged=self.target, epoch=2))
        self.assertEqual(actions, ("quiesce-release", "deactivate-release", "preserve-store", "discard-staged-release"))
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            self.recover(plan, Phase.ACTIVATED, self.observed(staged=self.target, epoch=2))
