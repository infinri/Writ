//! Scoped, transactional session lifecycle storage for a reviewed SQLite
//! connection. This module does not authenticate callers or open a ledger.

use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};

use crate::delegation::lifecycle::{ReplayError, Row, Snapshot, Transition};
use crate::delegation::{SessionBinding, SessionRef, SessionScope};

const MAX_REVISIONS: u64 = 4096;

const SCHEMA: &str = r#"
CREATE TABLE delegation_scopes (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    through INTEGER NOT NULL CHECK (through BETWEEN 1 AND 4096),
    PRIMARY KEY (tenant, project)
) STRICT, WITHOUT ROWID;

CREATE TABLE delegation_events (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision BETWEEN 1 AND 4096),
    session TEXT NOT NULL CHECK (length(CAST(session AS BLOB)) BETWEEN 1 AND 256),
    generation INTEGER NOT NULL CHECK (generation BETWEEN 1 AND 4294967295),
    principal TEXT CHECK (length(CAST(principal AS BLOB)) BETWEEN 1 AND 256),
    agent TEXT CHECK (length(CAST(agent AS BLOB)) BETWEEN 1 AND 256),
    parent TEXT CHECK (length(CAST(parent AS BLOB)) BETWEEN 1 AND 256),
    parent_generation INTEGER CHECK (parent_generation BETWEEN 1 AND 4294967295),
    CHECK ((parent IS NULL) = (parent_generation IS NULL)),
    CHECK (
        (principal IS NOT NULL AND agent IS NOT NULL) OR
        (principal IS NULL AND agent IS NULL AND parent IS NULL)
    ),
    PRIMARY KEY (tenant, project, revision)
) STRICT, WITHOUT ROWID;
"#;

#[derive(Debug)]
pub enum StoreError {
    Sqlite(rusqlite::Error),
    Commit(rusqlite::Error),
    Replay(ReplayError),
    RevisionConflict { current: u64 },
    InvalidRow,
}

impl StoreError {
    /// SQLite's bounded diagnostic code for a database failure.
    pub fn code(&self) -> Option<rusqlite::ErrorCode> {
        match self {
            Self::Sqlite(error) | Self::Commit(error) => error.sqlite_error_code(),
            _ => None,
        }
    }
}

impl From<rusqlite::Error> for StoreError {
    fn from(value: rusqlite::Error) -> Self {
        Self::Sqlite(value)
    }
}

impl From<ReplayError> for StoreError {
    fn from(value: ReplayError) -> Self {
        Self::Replay(value)
    }
}

/// Create the schema explicitly on a disposable store. A caller controls
/// file ownership, journaling and durability settings on its connection.
pub fn initialize(db: &mut Connection) -> Result<(), StoreError> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(SCHEMA)?;
    tx.commit()?;
    Ok(())
}

/// Record one lifecycle update after validating the complete ordered scope.
/// Concurrent updates at the same expected revision can succeed only once.
/// On a commit error, use [`reconcile`] at `expected_revision + 1`.
pub fn append(
    db: &mut Connection,
    scope: SessionScope<'_>,
    expected_revision: u64,
    transition: Transition<'_>,
) -> Result<u64, StoreError> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let revision = append_checked(&tx, scope, expected_revision, transition)?;
    tx.commit().map_err(StoreError::Commit)?;
    Ok(revision)
}

/// Stage the same checked transition inside the caller's workflow transaction.
/// The caller authenticates the writer and commits the enclosing transaction.
/// A refused transition rolls back its partial changes to a local savepoint.
pub fn append_in_transaction(
    tx: &mut rusqlite::Transaction<'_>,
    scope: SessionScope<'_>,
    expected_revision: u64,
    transition: Transition<'_>,
) -> Result<u64, StoreError> {
    let savepoint = tx.savepoint()?;
    let revision = append_checked(&savepoint, scope, expected_revision, transition)?;
    savepoint.commit()?;
    Ok(revision)
}

fn append_checked(
    db: &Connection,
    scope: SessionScope<'_>,
    expected_revision: u64,
    transition: Transition<'_>,
) -> Result<u64, StoreError> {
    let log = load(db, scope)?;
    if log.through != expected_revision {
        return Err(StoreError::RevisionConflict {
            current: log.through,
        });
    }
    let revision = expected_revision + 1;
    let next = Row {
        revision,
        scope,
        transition,
    };
    Snapshot::replay(
        scope,
        revision,
        MAX_REVISIONS,
        log.rows(scope).chain([next]),
    )?;
    insert_event(db, scope, revision, transition)?;
    set_revision(db, scope, revision)?;
    verify_retained(db, scope, revision, log.rows(scope).chain([next]))?;
    Ok(revision)
}

/// Outcome of importing an exact ordered history into the isolated store.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Import {
    Applied,
    AlreadyPresent,
}

/// Import one whole scope atomically from a caller-verified source snapshot.
/// A retry compares every supplied row against the verified destination
/// history, including when later transitions have already been appended.
pub fn import_history(
    db: &mut Connection,
    scope: SessionScope<'_>,
    through: u64,
    rows: &[Row<'_>],
) -> Result<Import, StoreError> {
    Snapshot::replay(scope, through, MAX_REVISIONS, rows.iter().copied())?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let log = load(&tx, scope)?;
    log.snapshot(scope)?;
    if log.through >= through && rows.iter().copied().eq(log.rows(scope).take(rows.len())) {
        tx.commit()?;
        return Ok(Import::AlreadyPresent);
    }
    if log.through != 0 {
        return Err(StoreError::RevisionConflict {
            current: log.through,
        });
    }
    for row in rows {
        insert_event(&tx, scope, row.revision, row.transition)?;
    }
    set_revision(&tx, scope, through)?;
    verify_retained(&tx, scope, through, rows.iter().copied())?;
    tx.commit().map_err(StoreError::Commit)?;
    Ok(Import::Applied)
}

/// Compare the retained rows with the history already validated under the
/// write lock. A successful SQLite statement can still fire a trigger that
/// changes a previous row, the new event or the scope high-water mark.
fn verify_retained<'a>(
    db: &Connection,
    scope: SessionScope<'a>,
    through: u64,
    mut expected: impl Iterator<Item = Row<'a>>,
) -> Result<(), StoreError> {
    let retained = load(db, scope)?;
    if retained.through != through
        || retained.rows(scope).any(|row| Some(row) != expected.next())
        || expected.next().is_some()
    {
        return Err(StoreError::InvalidRow);
    }
    Ok(())
}

/// Recover a scope from a caller-authenticated SQLite backup. Read the journal
/// and its revision under one snapshot, then release the source transaction
/// before taking the destination write lock. The caller pins the revision to
/// recover and independently establishes the backup's identity and freshness.
pub fn recover_scope(
    source: &mut Connection,
    destination: &mut Connection,
    scope: SessionScope<'_>,
    expected_revision: u64,
) -> Result<Import, StoreError> {
    let tx = source.transaction()?;
    let log = load(&tx, scope)?;
    if log.through != expected_revision {
        return Err(StoreError::RevisionConflict {
            current: log.through,
        });
    }
    tx.commit()?;
    let rows: Vec<_> = log.rows(scope).collect();
    import_history(destination, scope, expected_revision, &rows)
}

fn insert_event(
    db: &Connection,
    scope: SessionScope<'_>,
    revision: u64,
    transition: Transition<'_>,
) -> Result<(), StoreError> {
    let stored_revision = u32::try_from(revision).map_err(|_| StoreError::InvalidRow)?;
    let (session, principal, agent, parent) = match transition {
        Transition::Open { binding, parent } => (
            binding.session,
            Some(binding.principal),
            Some(binding.agent),
            parent,
        ),
        Transition::Close(session) => (session, None, None, None),
    };
    let changed = db.execute(
        "INSERT INTO delegation_events
         (tenant, project, revision, session, generation, principal, agent, parent, parent_generation)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
        params![
            scope.tenant, scope.project, stored_revision, session.id, session.generation,
            principal, agent, parent.map(|value| value.id), parent.map(|value| value.generation),
        ],
    )?;
    if changed != 1 {
        return Err(StoreError::InvalidRow);
    }
    Ok(())
}

fn set_revision(db: &Connection, scope: SessionScope<'_>, revision: u64) -> Result<(), StoreError> {
    let stored_revision = u32::try_from(revision).map_err(|_| StoreError::InvalidRow)?;
    let changed = db.execute(
        "INSERT INTO delegation_scopes (tenant, project, through) VALUES (?1, ?2, ?3)
         ON CONFLICT (tenant, project) DO UPDATE SET through = excluded.through",
        params![scope.tenant, scope.project, stored_revision],
    )?;
    if changed != 1 {
        return Err(StoreError::InvalidRow);
    }
    Ok(())
}

/// Read high-water mark and all events under one read transaction. The
/// borrowed result prevents a consumer from retaining a stale snapshot by
/// accident. A subsequent authorization still needs its own use-time view.
pub fn inspect<T>(
    db: &mut Connection,
    scope: SessionScope<'_>,
    use_view: impl FnOnce(u64, &Snapshot<'_>) -> T,
) -> Result<T, StoreError> {
    read_view(db, scope, |log, snapshot| use_view(log.through, snapshot))
}

/// Comparison of an exact attempted transition with its scoped revision.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reconciliation {
    /// The recorded transition equals the attempted transition.
    Match,
    /// The verified log ends before the attempted revision.
    Absent,
    /// The revision contains a different transition.
    Conflict,
}

/// Reconcile against the complete, validated log in a consistent read view.
/// A matching row confirms persisted state at this revision. Publisher
/// attribution requires authenticated write provenance at the service boundary.
pub fn reconcile(
    db: &mut Connection,
    scope: SessionScope<'_>,
    revision: u64,
    attempted: Transition<'_>,
) -> Result<Reconciliation, StoreError> {
    if !(1..=MAX_REVISIONS).contains(&revision) {
        return Err(ReplayError::Revision.into());
    }
    read_view(db, scope, |log, _| {
        match log.events.get((revision - 1) as usize) {
            Some(event) if event.borrow(scope).transition == attempted => Reconciliation::Match,
            Some(_) => Reconciliation::Conflict,
            None => Reconciliation::Absent,
        }
    })
}

fn read_view<T>(
    db: &mut Connection,
    scope: SessionScope<'_>,
    use_view: impl FnOnce(&ScopedLog, &Snapshot<'_>) -> T,
) -> Result<T, StoreError> {
    let tx = db.transaction()?;
    let log = load(&tx, scope)?;
    let snapshot = log.snapshot(scope)?;
    let result = use_view(&log, &snapshot);
    tx.commit()?;
    Ok(result)
}

struct ScopedLog {
    through: u64,
    events: Vec<Event>,
}

impl ScopedLog {
    fn rows<'a>(&'a self, scope: SessionScope<'a>) -> impl Iterator<Item = Row<'a>> {
        self.events.iter().map(move |event| event.borrow(scope))
    }

    fn snapshot<'a>(&'a self, scope: SessionScope<'a>) -> Result<Snapshot<'a>, ReplayError> {
        Snapshot::replay(scope, self.through, MAX_REVISIONS, self.rows(scope))
    }
}

struct Event {
    revision: u32,
    session: String,
    generation: u32,
    opening: Option<Opening>,
}

struct Opening {
    principal: String,
    agent: String,
    parent: Option<(String, u32)>,
}

impl Event {
    fn borrow<'a>(&'a self, scope: SessionScope<'a>) -> Row<'a> {
        let session = SessionRef {
            id: &self.session,
            generation: self.generation,
        };
        let transition = match &self.opening {
            Some(open) => Transition::Open {
                binding: SessionBinding {
                    scope,
                    session,
                    principal: &open.principal,
                    agent: &open.agent,
                },
                parent: open.parent.as_ref().map(|(id, generation)| SessionRef {
                    id,
                    generation: *generation,
                }),
            },
            None => Transition::Close(session),
        };
        Row {
            revision: u64::from(self.revision),
            scope,
            transition,
        }
    }
}

fn load(db: &Connection, scope: SessionScope<'_>) -> Result<ScopedLog, StoreError> {
    let through = db
        .query_row(
            "SELECT through FROM delegation_scopes WHERE tenant = ?1 AND project = ?2",
            params![scope.tenant, scope.project],
            |row| row.get::<_, u32>(0),
        )
        .optional()?
        .unwrap_or_default();
    if u64::from(through) > MAX_REVISIONS {
        return Err(ReplayError::Capacity.into());
    }
    let mut statement = db.prepare(
        "SELECT revision, session, generation, principal, agent, parent, parent_generation
         FROM delegation_events WHERE tenant = ?1 AND project = ?2 ORDER BY revision
         LIMIT ?3",
    )?;
    let mut rows = statement.query(params![scope.tenant, scope.project, through + 1])?;
    let mut events = Vec::new();
    while let Some(row) = rows.next()? {
        let parent = match (row.get(5)?, row.get(6)?) {
            (Some(id), Some(generation)) => Some((id, generation)),
            (None, None) => None,
            _ => return Err(StoreError::InvalidRow),
        };
        let opening = match (row.get(3)?, row.get(4)?) {
            (Some(principal), Some(agent)) => Some(Opening {
                principal,
                agent,
                parent,
            }),
            (None, None) if parent.is_none() => None,
            _ => return Err(StoreError::InvalidRow),
        };
        events.push(Event {
            revision: row.get(0)?,
            session: row.get(1)?,
            generation: row.get(2)?,
            opening,
        });
    }
    Ok(ScopedLog {
        through: u64::from(through),
        events,
    })
}

#[cfg(test)]
#[path = "delegation_store_tests.rs"]
mod tests;
