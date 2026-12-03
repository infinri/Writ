"""Contract parity and semantic markup checks for the static candidate."""

from html.parser import HTMLParser
import unittest

from backup_fixture import inventory, sha256
from restore_preview import project_restore_preview, render_restore_preview
from restore_workflow import Destination, VerificationReport, preview_restore, review_restore, stage_restore
from test_install_fixture import FILES, PACKAGE_A, installation


class Markup(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.tags = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class RestorePreviewTests(unittest.TestCase):
    def setUp(self):
        installed = installation("a", 1, 1, (1,), PACKAGE_A)
        identity = installed.identity
        raw = inventory(identity, FILES)
        self.preview = preview_restore(
            raw, FILES, expected_identity=identity, expected_manifest_sha256=sha256(raw),
            destination=Destination(installed.scope, "private-destination", 1),
        )
        self.staged = stage_restore(self.preview, self.preview.binding, raw, FILES)
        self.ready = review_restore(self.staged, VerificationReport(self.staged.binding, True, True))

    def test_projection_and_html_report_every_phase_without_private_data(self):
        for progress, status, values in (
            (self.preview, "Preview ready", ["Verified", "Pending", "Pending"]),
            (self.staged, "Backup staged", ["Verified", "Pending", "Pending"]),
            (self.ready, "Ready for operator review", ["Verified", "Verified", "Verified"]),
        ):
            with self.subTest(phase=progress.phase):
                current_state = (progress.binding, progress.phase)
                view = project_restore_preview(progress, current_state=current_state)
                html = render_restore_preview(progress, current_state=current_state)
                self.assertEqual(view["status"], status)
                self.assertEqual(list(view["checks"].values()), values)
                self.assertIn(f'<p role="status">{status}</p>', html)
                for label, check in view["checks"].items():
                    self.assertIn(f"<dt>{label}</dt><dd>{check}</dd>", html)
                for private in ("private-destination", progress.binding, progress.backup.manifest_sha256,
                                progress.backup.identity.source_revision, *FILES):
                    self.assertNotIn(private, html)
                    self.assertNotIn(private, repr(view))

    def test_stale_and_unavailable_hide_check_results(self):
        for progress, status in ((None, "Restore status unavailable"),
                                 (self.preview, "Restore preview is stale")):
            with self.subTest(status=status):
                current_state = (self.staged.binding, self.staged.phase)
                view = project_restore_preview(progress, current_state=current_state)
                self.assertEqual(view["status"], status)
                self.assertEqual(view["checks"], {})
                document = render_restore_preview(progress, current_state=current_state)
                self.assertIn(status, document)
                self.assertNotIn("Verified", document)

    def test_static_markup_has_landmark_and_text_status_with_no_runtime_assets(self):
        document = render_restore_preview(self.ready, current_state=(self.ready.binding, self.ready.phase))
        tags = Markup(document).tags
        self.assertIn(("html", {"lang": "en"}), tags)
        self.assertEqual(sum(tag == "main" for tag, _ in tags), 1)
        self.assertEqual(sum(tag == "h1" for tag, _ in tags), 1)
        self.assertEqual(sum(attrs.get("role") == "status" for _, attrs in tags), 1)
        self.assertFalse(any(tag in {"script", "link", "form"} or "src" in attrs for tag, attrs in tags))
