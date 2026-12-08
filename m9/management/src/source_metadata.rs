//! Scoped curator mutations on the knowledge owner's publication database.
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use std::{path::PathBuf, time::Duration};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::{
    knowledge::{MetadataBoundary, MetadataRequest},
    Error, PinnedPrincipal, Realm, Result, Role, Scope,
};

pub const SCHEMA: &str = include_str!("source_metadata.sql");
pub struct MetadataOwner(pub PathBuf);

impl MetadataBoundary for MetadataOwner {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: MetadataRequest,
    ) -> Result<Value> {
        let principal = guard.principal();
        if principal.realm != Realm::Management
            || !guard.still_valid()
            || !principal
                .grants
                .iter()
                .any(|g| g.role == Role::KnowledgeCurator && g.scope == *scope)
        {
            return Err(Error::Unauthorized);
        }
        if !self.0.is_absolute() {
            return Err(Error::Unavailable);
        }
        let mut db = Connection::open_with_flags(
            &self.0,
            OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(|_| Error::Unavailable)?;
        db.busy_timeout(Duration::from_millis(200))
            .map_err(|_| Error::Unavailable)?;
        db.execute_batch(
            "PRAGMA trusted_schema=OFF; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL",
        )
        .map_err(|_| Error::Unavailable)?;
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|_| Error::Unavailable)?;
        let (app, version, mode): (i64, i64, String) = tx
            .query_row(
                "SELECT application_id, user_version, journal_mode
                 FROM pragma_application_id, pragma_user_version, pragma_journal_mode",
                [],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .map_err(|_| Error::Unavailable)?;
        if app != 1464553521
            || !matches!(version, 2..=4)
            || !matches!(mode.as_str(), "delete" | "persist" | "truncate")
        {
            return Err(Error::Unavailable);
        }
        let source = match &request {
            MetadataRequest::Inspect(source) => source,
            MetadataRequest::Edit(edit) => &edit.source,
        };
        let policy: String = tx.query_row(
            "SELECT policy_digest FROM knowledge_publications p WHERE tenant=?1 AND project=?2 AND (
                EXISTS(SELECT 1 FROM knowledge_sources WHERE tenant=?1 AND project=?2 AND source_ref=?3)
                OR EXISTS(SELECT 1 FROM knowledge_metadata_revisions WHERE tenant=?1 AND project=?2 AND source_ref=?3))",
            params![scope.tenant, scope.project, source], |r| r.get(0))
            .optional().map_err(|_| Error::Unavailable)?.ok_or(Error::NotFound)?;
        let previous: Option<(i64, i64, String)> = tx
            .query_row(
                "SELECT revision, classification_revision, metadata FROM knowledge_metadata_revisions
                 WHERE tenant=? AND project=? AND source_ref=? ORDER BY revision DESC LIMIT 1",
                params![scope.tenant, scope.project, source],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .optional()
            .map_err(|_| Error::Unavailable)?;
        let (head, classification, old) = match previous {
            None => (0, 0, Value::Null),
            Some((head, class, text)) => (
                head,
                class,
                json::parse(text.as_bytes()).map_err(|_| Error::Unavailable)?,
            ),
        };
        let scope_value = json::obj([
            ("tenant", json::s(&scope.tenant)),
            ("project", json::s(&scope.project)),
        ]);
        let MetadataRequest::Edit(edit) = request else {
            return Ok(json::obj([
                ("advisory", Value::Bool(true)),
                ("scope", scope_value),
                ("source", json::s(source)),
                ("revision", Value::Int(head)),
                ("fields", old),
                ("policy_digest", json::s(&policy)),
                ("classification_revision", Value::Int(classification)),
            ]));
        };
        let intent = json::obj([
            ("operation", json::s("knowledge.metadata.edit")),
            ("tenant", json::s(&scope.tenant)),
            ("project", json::s(&scope.project)),
            ("subject", json::s(&principal.subject)),
            ("source", json::s(&edit.source)),
            ("expected_revision", Value::Int(edit.expected_revision)),
            ("policy_digest", json::s(&edit.policy_digest)),
            ("metadata", edit.metadata.clone()),
        ]);
        let binding = Digest::of_bytes(intent.to_json_text().as_bytes());
        let receipt = |seq, revision, classification| {
            json::obj([
                ("audit_sequence", Value::Int(seq)),
                ("revision", Value::Int(revision)),
                ("classification_revision", Value::Int(classification)),
                ("request_digest", json::s(binding.as_str())),
            ])
        };
        if !edit.preview {
            let replay: Option<(String, i64, i64, i64)> = tx
                .query_row(
                    "SELECT request_digest,seq,revision,classification_revision FROM knowledge_metadata_revisions
                     WHERE tenant=? AND project=? AND subject=? AND request_key=?",
                    params![scope.tenant, scope.project, principal.subject, edit.key],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
                )
                .optional()
                .map_err(|_| Error::Unavailable)?;
            if let Some((digest, seq, revision, classification)) = replay {
                if digest != binding.as_str() {
                    return Err(Error::IdempotencyConflict);
                }
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                return Ok(receipt(seq, revision, classification));
            }
        }
        if policy != edit.policy_digest {
            return Err(Error::RevisionConflict);
        }
        if head != edit.expected_revision {
            return Err(Error::RevisionConflict);
        }
        let revision = head + 1;
        let changed = old.get("authority_level") != edit.metadata.get("authority_level");
        let classification = if changed { revision } else { classification };
        if edit.preview {
            return Ok(json::obj([
                ("preview", Value::Bool(true)),
                ("scope", scope_value),
                ("source", json::s(&edit.source)),
                ("before", old),
                ("after", edit.metadata),
                ("expected_revision", Value::Int(head)),
                ("revision", Value::Int(revision)),
                ("withdraws_source_window", Value::Bool(changed)),
            ]));
        }
        tx.execute(
            "INSERT INTO knowledge_metadata_revisions
                (tenant, project, source_ref, revision, classification_revision, subject, happened,
                 request_key, request_digest, metadata)
             VALUES (?,?,?,?,?,?,unixepoch(),?,?,?)",
            params![
                scope.tenant,
                scope.project,
                edit.source,
                revision,
                classification,
                principal.subject,
                edit.key,
                binding.as_str(),
                edit.metadata.to_json_text()
            ],
        )
        .map_err(|_| Error::Unavailable)?;
        let seq = tx.last_insert_rowid();
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(|_| Error::Unavailable)?;
        Ok(receipt(seq, revision, classification))
    }
}
