//! Installation-bound management component diagnostics and durable configuration receipts.
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use std::{io::Write, path::PathBuf, time::Duration};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::{
    settings::{LoggingBoundary, LoggingRequest},
    Error, PinnedPrincipal, Result, Scope,
};

pub const SCHEMA: &str = include_str!("installation_logging.sql");

pub struct LoggingOwner {
    pub path: PathBuf,
    pub installation: String,
    pub generation: String,
}

fn unavailable<T>(_: T) -> Error {
    Error::Unavailable
}

#[derive(Clone)]
struct Setting {
    level: String,
    sink: String,
    revision: i64,
}
impl Setting {
    fn value(&self) -> Value {
        json::obj([
            ("level", json::s(&self.level)),
            ("sink", json::s(&self.sink)),
            ("revision", Value::Int(self.revision)),
        ])
    }
}
fn at(db: &Connection, component: &str, version: Option<i64>) -> Result<Setting> {
    let row = db.query_row("SELECT level,sink,revision FROM logging_versions WHERE component=?1 AND (?2 IS NULL OR revision=?2) ORDER BY revision DESC LIMIT 1",
        (component, version), |r|Ok(Setting{level:r.get(0)?,sink:r.get(1)?,revision:r.get(2)?})).optional().map_err(unavailable)?;
    match row {
        Some(s)
            if matches!(s.level.as_str(), "error" | "info")
                && matches!(s.sink.as_str(), "stderr" | "local-journal")
                && (1..=json::MAX_SAFE_INTEGER).contains(&s.revision) =>
        {
            Ok(s)
        }
        None if version.is_none_or(|rev| rev == 0) => Ok(Setting {
            level: "error".into(),
            sink: "stderr".into(),
            revision: 0,
        }),
        _ => Err(Error::Unavailable),
    }
}
impl LoggingOwner {
    fn open(&self, write: bool) -> Result<Connection> {
        if !self.path.is_absolute() {
            return Err(Error::Unavailable);
        }
        let flags = if write {
            OpenFlags::SQLITE_OPEN_READ_WRITE
        } else {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        };
        let db = Connection::open_with_flags(&self.path, flags | OpenFlags::SQLITE_OPEN_NOFOLLOW)
            .map_err(unavailable)?;
        db.busy_timeout(Duration::from_millis(200))
            .map_err(unavailable)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL")
            .map_err(unavailable)?;
        let (app, version, mode): (i64, i64, String) = db
            .query_row(
                "SELECT application_id,user_version,journal_mode
             FROM pragma_application_id,pragma_user_version,pragma_journal_mode",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .map_err(unavailable)?;
        if app != 1464423244
            || version != 1
            || !matches!(mode.as_str(), "delete" | "truncate" | "persist")
        {
            return Err(Error::Unavailable);
        }
        Ok(db)
    }
    fn scope(&self, db: &Connection) -> Result<Scope> {
        db.query_row("SELECT tenant,project FROM logging_installation WHERE singleton=1 AND installation=? AND generation=?",
            (&self.installation,&self.generation),|row|Ok(Scope{tenant:row.get(0)?,project:row.get(1)?})).optional()
            .map_err(unavailable)?.ok_or(Error::Unavailable)
    }

    /// Called for real command completions. Outcomes and component names come from the dispatcher.
    pub fn emit(&self, component: &str, success: bool, stderr: &mut impl Write) -> Result<()> {
        if !matches!(
            component,
            "knowledge" | "recall" | "access-review" | "settings"
        ) {
            return Err(Error::InvalidRequest);
        }
        // One consistent snapshot resolves the selected sink. Only the fixed local journal can receive a write.
        let mut db = self.open(true)?;
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(unavailable)?;
        self.scope(&tx)?;
        let setting = at(&tx, component, None)?;
        if success && setting.level == "error" {
            return Ok(());
        }
        let (level, outcome) = if success {
            ("info", "completed")
        } else {
            ("error", "refused")
        };
        if setting.sink == "local-journal" {
            tx.execute("INSERT INTO component_log(occurred,component,level,result) VALUES(unixepoch(),?,?,?)",
                (component,level,outcome)).map_err(unavailable)?;
            tx.commit().map_err(unavailable)?;
        } else {
            drop(tx);
            writeln!(
                stderr,
                "writ component={component} level={level} result={outcome}"
            )
            .map_err(unavailable)?;
        }
        Ok(())
    }
}

impl LoggingBoundary for LoggingOwner {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: LoggingRequest,
    ) -> Result<Value> {
        if request.installation != self.installation
            || !guard.installation_admin(scope, &self.installation)
        {
            return Err(Error::NotFound);
        }
        let change = request.change.as_ref();
        let commit = change.and_then(|c| c.confirmation.as_ref());
        let mut db = self.open(commit.is_some())?;
        let tx = db
            .transaction_with_behavior(if commit.is_some() {
                TransactionBehavior::Exclusive
            } else {
                TransactionBehavior::Deferred
            })
            .map_err(unavailable)?;
        if self.scope(&tx)? != *scope {
            return Err(Error::NotFound);
        }
        let subject = &guard.principal().subject;
        let component = &request.component;
        let scope_value = json::obj([
            ("tenant", json::s(&scope.tenant)),
            ("project", json::s(&scope.project)),
        ]);
        let (audit_sequence, audit_digest): (i64, String) = tx
            .query_row(
                "SELECT seq,entry_digest FROM logging_versions ORDER BY seq DESC LIMIT 1",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .map_err(unavailable)?
            .unwrap_or((0, "genesis".into()));
        if audit_sequence < 0 || (audit_sequence > 0 && !writ_kernel::ids::is_digest(&audit_digest))
        {
            return Err(Error::Unavailable);
        }
        let report = |state: &Setting| {
            json::obj([
                ("advisory", Value::Bool(true)),
                ("scope", scope_value.clone()),
                ("installation", json::s(&self.installation)),
                ("component", json::s(component)),
                ("configuration", state.value()),
                ("security_audit", json::s("mandatory")),
                ("audit_sequence", Value::Int(audit_sequence)),
                ("audit_head", json::s(&audit_digest)),
            ])
        };
        let current = at(&tx, component, None)?;
        let Some(change) = change else {
            return Ok(report(&current));
        };
        if !matches!(change.level.as_str(), "info" | "error")
            || !matches!(change.sink.as_str(), "stderr" | "local-journal")
            || !matches!(
                component.as_str(),
                "knowledge" | "recall" | "access-review" | "settings"
            )
        {
            return Err(Error::InvalidRequest);
        }
        let prior: Option<(String, i64, String)> = if let Some((_, key)) = commit {
            tx.query_row("SELECT component,revision,preview_digest FROM logging_versions WHERE subject=? AND request_key=?",
                (subject,key),|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional().map_err(unavailable)?
        } else {
            None
        };
        if prior.as_ref().is_some_and(|(name, rev, _)| {
            name != component || Some(*rev) != change.expected_revision.checked_add(1)
        }) {
            return Err(Error::IdempotencyConflict);
        }
        let before = if prior.is_some() {
            at(&tx, component, Some(change.expected_revision))?
        } else {
            current
        };
        if before.revision != change.expected_revision {
            return Err(Error::RevisionConflict);
        }
        let revision = before
            .revision
            .checked_add(1)
            .filter(|v| *v <= json::MAX_SAFE_INTEGER)
            .ok_or(Error::LimitExceeded)?;
        let next = Setting {
            level: change.level.clone(),
            sink: change.sink.clone(),
            revision,
        };
        let reviewed = json::obj([
            ("contract", json::s("writ-installation-logging-preview/1")),
            ("installation", json::s(&self.installation)),
            ("generation", json::s(&self.generation)),
            ("scope", scope_value.clone()),
            ("subject", json::s(subject)),
            ("component", json::s(component)),
            ("before", before.value()),
            ("after", next.value()),
        ]);
        let digest = Digest::of_bytes(reviewed.to_json_text().as_bytes());
        let Some((submitted, key)) = commit else {
            return Ok(json::obj([
                ("preview", Value::Bool(true)),
                ("scope", scope_value),
                ("installation", json::s(&self.installation)),
                ("component", json::s(component)),
                ("configuration", before.value()),
                ("proposed", next.value()),
                ("preview_digest", json::s(digest.as_str())),
                ("security_audit", json::s("mandatory")),
            ]));
        };
        if submitted != digest.as_str() || prior.as_ref().is_some_and(|(_, _, d)| d != submitted) {
            return Err(Error::IdempotencyConflict);
        }
        if prior.is_none() {
            let sequence = audit_sequence
                .checked_add(1)
                .filter(|v| *v <= json::MAX_SAFE_INTEGER)
                .ok_or(Error::LimitExceeded)?;
            let happened: i64 = tx
                .query_row("SELECT unixepoch()", [], |r| r.get(0))
                .map_err(unavailable)?;
            let event = json::obj([
                ("contract", json::s("writ-installation-logging-audit/1")),
                ("installation", json::s(&self.installation)),
                ("generation", json::s(&self.generation)),
                ("scope", scope_value),
                ("sequence", Value::Int(sequence)),
                ("previous", json::s(&audit_digest)),
                ("subject", json::s(subject)),
                ("request_id", json::s(key)),
                ("component", json::s(component)),
                ("configuration", next.value()),
                ("preview_digest", json::s(submitted)),
                ("happened", Value::Int(happened)),
            ]);
            let entry = Digest::of_bytes(event.to_json_text().as_bytes());
            let changed = tx
                .execute(
                    "INSERT INTO logging_versions(seq,component,revision,level,sink,subject,
                     happened,request_key,preview_digest,previous_digest,entry_digest)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    rusqlite::params![
                        sequence,
                        component,
                        revision,
                        next.level,
                        next.sink,
                        subject,
                        happened,
                        key,
                        submitted,
                        audit_digest,
                        entry.as_str()
                    ],
                )
                .map_err(unavailable)?;
            if changed != 1 {
                return Err(Error::Unavailable);
            }
        }
        let event: String = tx
            .query_row(
                "SELECT entry_digest FROM logging_versions WHERE subject=? AND request_key=?",
                (subject, key),
                |r| r.get(0),
            )
            .map_err(unavailable)?;
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(unavailable)?;
        Ok(json::obj([
            ("installation", json::s(&self.installation)),
            ("component", json::s(component)),
            ("configuration", next.value()),
            ("audit_record", json::s(&event)),
            ("request_key", json::s(key)),
            ("preview_digest", json::s(submitted)),
        ]))
    }
}
