from dataclasses import replace
from hashlib import sha256
from unittest import TestCase

from approval_history import HistoricalRow, HistorySnapshot, KINDS, compare_carried_history


def digest(text):
    return sha256(text.encode("ascii")).hexdigest()


class ApprovalHistoryTest(TestCase):
    def setUp(self):
        rows = tuple(HistoricalRow(kind, digest(f"{kind}-id"), digest(f"{kind}-row")) for kind in KINDS)
        self.source = HistorySnapshot("tenant", "project", digest("source-schema"), rows)
        self.staged = replace(self.source, schema_sha256=digest("staged-schema"), rows=rows[::-1])

    def compare(self, staged, source=None):
        return compare_carried_history(
            self.source if source is None else source, staged,
            expected_source_sha256=self.source.digest, expected_staged_schema=self.staged.schema_sha256,
        )

    def test_exact_history_and_order_independently_bind_source_and_target(self):
        comparison = self.compare(self.staged)
        self.assertEqual(comparison.source_sha256, self.source.digest)
        self.assertEqual(comparison.staged_sha256, self.staged.digest)
        self.assertEqual(comparison.row_counts, tuple((kind, 1) for kind in KINDS))
        self.assertEqual(self.compare(replace(self.staged, rows=self.source.rows)), comparison)

    def test_refuses_missing_changed_new_and_remapped_history(self):
        for index, original in enumerate(self.staged.rows):
            other = self.staged.rows[:index] + self.staged.rows[index + 1:]
            for rows in (
                other,
                (*other, replace(original, content_sha256=digest("modified-row"))),
                (*other, replace(original, identity_sha256=digest("new-identity"))),
                (*self.staged.rows, replace(original, identity_sha256=digest("unexpected-extra"))),
            ):
                with self.subTest(kind=original.kind, rows=len(rows)):
                    with self.assertRaisesRegex(ValueError, "carried historical rows differ"):
                        self.compare(replace(self.staged, rows=rows))
        with self.assertRaisesRegex(ValueError, "duplicate historical"):
            replace(self.staged, rows=(*self.source.rows, self.source.rows[0]))

    def test_scope_schema_and_source_require_independent_bindings(self):
        with self.assertRaisesRegex(ValueError, "differ in scope"):
            self.compare(replace(self.staged, project="another"))
        with self.assertRaisesRegex(ValueError, "schema transition"):
            self.compare(self.source)
        with self.assertRaisesRegex(ValueError, "pinned source snapshot"):
            self.compare(self.staged, source=replace(self.source, rows=self.source.rows[:-1]))

    def test_source_must_cover_required_collision_records(self):
        source = replace(self.source, rows=tuple(row for row in self.source.rows if row.kind != "grant-use"))
        staged = replace(self.staged, rows=source.rows)
        with self.assertRaisesRegex(ValueError, "missing required collision records"):
            compare_carried_history(source, staged, expected_source_sha256=source.digest,
                                    expected_staged_schema=staged.schema_sha256)
