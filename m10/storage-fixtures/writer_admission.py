"""Disposable SQLite readback for the M10 staged migration admission contract."""

from contextlib import contextmanager

from migration_model import WriterAdmissionReadback, plan_rollback


_SCHEMA = """
CREATE TABLE fixture_writer_admission (
    row_id INTEGER PRIMARY KEY CHECK (row_id = 1),
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    source_digest TEXT NOT NULL,
    staged_digest TEXT NOT NULL,
    epoch INTEGER NOT NULL CHECK (epoch >= 1),
    admitted_epoch INTEGER CHECK (admitted_epoch BETWEEN 1 AND epoch)
) STRICT
"""


class WriterAdmissionConflict(ValueError):
    """The exact migration binding or expected writer fence differs."""


def _validate_epoch(epoch):
    if type(epoch) is not int or not 1 <= epoch < (1 << 63):
        raise ValueError("expected a positive SQLite-compatible writer epoch")


@contextmanager
def _transaction(sql, *, write):
    sql.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        sql.execute("COMMIT")
    except BaseException:
        if sql.in_transaction:
            sql.execute("ROLLBACK")
        raise


class WriterAdmission:
    """Keep one scoped migration decision alongside a disposable staging store."""

    def __init__(self, plan, retained, staged):
        plan_rollback(plan, retained, staged, current_epoch=1)
        if staged.digest != plan.staged_digest:
            raise ValueError("admission requires the exact staged projection")
        self._binding = (*retained.scope, plan.source_digest, plan.staged_digest)

    def initialize(self, sql, epoch):
        """Create the unadmitted decision once in a caller-owned fixture database."""
        _validate_epoch(epoch)
        with _transaction(sql, write=True):
            sql.execute(_SCHEMA)
            sql.execute(
                "INSERT INTO fixture_writer_admission VALUES (1, ?, ?, ?, ?, ?, NULL)",
                (*self._binding, epoch),
            )
            return self._read(sql, epoch)

    def read(self, sql, expected_epoch):
        """Recover the exact admission or its absence under the current fence."""
        _validate_epoch(expected_epoch)
        with _transaction(sql, write=False):
            return self._read(sql, expected_epoch)

    def read_current(self, sql):
        """Discover the durable fence and admission after an uncertain commit."""
        with _transaction(sql, write=False):
            return self._read(sql, expected_epoch=None)

    def record_admission(self, sql, expected_epoch):
        """Record a fixture caller's already-made decision at the expected fence."""
        _validate_epoch(expected_epoch)
        with _transaction(sql, write=True):
            current = self._read(sql, expected_epoch)
            if current.admitted_epoch is not None:
                return current
            changed = sql.execute(
                "UPDATE fixture_writer_admission SET admitted_epoch = epoch WHERE row_id = 1",
            )
            updated = self._read(sql, expected_epoch)
            if changed.rowcount != 1 or updated.admitted_epoch != expected_epoch:
                raise WriterAdmissionConflict("writer admission did not persist")
            return updated

    def advance_fence(self, sql, expected_epoch):
        """Advance the fixture fence and preserve the first admission observation."""
        _validate_epoch(expected_epoch)
        _validate_epoch(expected_epoch + 1)
        with _transaction(sql, write=True):
            current = self._read(sql, expected_epoch)
            changed = sql.execute(
                "UPDATE fixture_writer_admission SET epoch = epoch + 1 WHERE row_id = 1",
            )
            updated = self._read(sql, expected_epoch + 1)
            if changed.rowcount != 1 or updated.admitted_epoch != current.admitted_epoch:
                raise WriterAdmissionConflict("writer fence or admission did not persist")
            return updated

    def _read(self, sql, expected_epoch):
        rows = sql.execute(
            "SELECT tenant, project, source_digest, staged_digest, epoch, admitted_epoch "
            "FROM fixture_writer_admission LIMIT 2",
        ).fetchall()
        if len(rows) != 1 or rows[0][:4] != self._binding:
            raise WriterAdmissionConflict("writer admission database differs from the migration or fence")
        tenant, project, source, staged, epoch, admitted = rows[0]
        _validate_epoch(epoch)
        if expected_epoch is not None and epoch != expected_epoch:
            raise WriterAdmissionConflict("writer admission database differs from the migration or fence")
        if admitted is not None and (type(admitted) is not int or not 1 <= admitted <= epoch):
            raise WriterAdmissionConflict("invalid recorded writer admission epoch")
        return WriterAdmissionReadback((tenant, project), source, staged, epoch, admitted)
