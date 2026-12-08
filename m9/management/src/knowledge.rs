//! Read the M7 lexical generation admitted by the scoped knowledge policy owner.
use evidence_catalog::{DurableCatalog, ReadLimits, ReadPin, SourceWindows};
use rusqlite::{Connection, OpenFlags, OptionalExtension};
use std::{path::PathBuf, time::Duration};
use writ_kernel::{
    ids,
    json::{self, Value},
};
use writ_policy_management_lab::{knowledge::KnowledgeBoundary, Error, Result, Scope};

pub const POLICY_SCHEMA: &str = include_str!("knowledge_policy.sql");

pub struct KnowledgeReader {
    pub directory: PathBuf,
    pub policy: PathBuf,
}

impl KnowledgeBoundary for KnowledgeReader {
    fn read(&self, scope: &Scope, query: &str, inspect: bool) -> Result<Value> {
        if !self.directory.is_absolute() || !self.policy.is_absolute() {
            return Err(Error::Unavailable);
        }
        let mut db = Connection::open_with_flags(
            &self.policy,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(|_| Error::Unavailable)?;
        db.busy_timeout(Duration::from_millis(200))
            .map_err(|_| Error::Unavailable)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON")
            .map_err(|_| Error::Unavailable)?;
        let tx = db.transaction().map_err(|_| Error::Unavailable)?;
        let metadata: (i64,i64,String) = tx.query_row(
            "SELECT application_id,user_version,journal_mode FROM pragma_application_id,pragma_user_version,pragma_journal_mode",
            [], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?))).map_err(|_| Error::Unavailable)?;
        // Rollback journaling orders the result against policy replacement or revocation.
        if metadata.0 != 1464553521
            || metadata.1 != 1
            || !matches!(metadata.2.as_str(), "delete" | "truncate" | "persist")
        {
            return Err(Error::Unavailable);
        }
        let params = [&scope.tenant, &scope.project];
        let (policy,revision,digest,generation): (String,i64,String,i64) = tx.query_row(
            "SELECT policy_digest,checkpoint_revision,checkpoint_digest,generation FROM knowledge_publications
             WHERE tenant=?1 AND project=?2", params, |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)))
            .optional().map_err(|_| Error::Unavailable)?.ok_or(Error::NotFound)?;
        if !ids::is_digest(&policy) || !ids::is_digest(&digest) {
            return Err(Error::Unavailable);
        }
        let mut windows = SourceWindows::default();
        let mut filter = Vec::new();
        {
            let mut stmt = tx
                .prepare(
                    "SELECT source_ref,observed_from,observed_through FROM knowledge_sources
                WHERE tenant=?1 AND project=?2 ORDER BY source_ref LIMIT 129",
                )
                .map_err(|_| Error::Unavailable)?;
            let sources = stmt
                .query_map(params, |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, i64>(2)?,
                    ))
                })
                .map_err(|_| Error::Unavailable)?;
            for source in sources {
                let (name, first, last) = source.map_err(|_| Error::Unavailable)?;
                if filter.len() == 128 {
                    return Err(Error::LimitExceeded);
                }
                windows
                    .insert(&name, unsigned(first)?, unsigned(last)?)
                    .map_err(|_| Error::Unavailable)?;
                filter.push(json::obj([
                    ("source", json::s(&name)),
                    ("from", json::s(&first.to_string())),
                    ("through", json::s(&last.to_string())),
                ]));
            }
        }
        let pin = ReadPin {
            scope: evidence_catalog::Scope {
                tenant: &scope.tenant,
                project: &scope.project,
            },
            checkpoint_revision: unsigned(revision)?,
            checkpoint_digest: digest.as_str(),
            generation: unsigned(generation)?,
        };
        let limits = ReadLimits {
            max_postings: 500_000,
            max_matches: 50,
            context_bytes: 65536,
        };
        let result = DurableCatalog::with_selected_reader(
            &self.directory,
            pin,
            limits,
            Some(&windows),
            |reader| {
                let found = reader.inspect(query).map_err(|_| Error::InvalidRequest)?;
                let mut matches = Vec::new();
                for hit in found.matches {
                    let mut fields = json::Map::from([
                        ("digest".into(), json::s(hit.evidence.digest().as_str())),
                        ("matched_terms".into(), Value::Int(hit.matched_terms as i64)),
                    ]);
                    if !inspect {
                        let text = std::str::from_utf8(hit.evidence.payload())
                            .map_err(|_| Error::Unavailable)?;
                        fields.insert("text".into(), json::s(text));
                    }
                    matches.push(Value::Obj(fields));
                }
                let mut fields = json::Map::from([
                    ("advisory".into(), Value::Bool(true)),
                    (
                        "scope".into(),
                        json::obj([
                            ("tenant", json::s(&scope.tenant)),
                            ("project", json::s(&scope.project)),
                        ]),
                    ),
                    ("checkpoint_digest".into(), json::s(&digest)),
                    ("generation".into(), json::s(&generation.to_string())),
                    ("policy_digest".into(), json::s(&policy)),
                    ("matches".into(), Value::Arr(matches)),
                ]);
                if inspect {
                    fields.insert("source_windows".into(), Value::Arr(filter));
                    fields.insert(
                        "eligible_candidates".into(),
                        found
                            .eligible_candidates
                            .map_or(Value::Null, |v| Value::Int(v as i64)),
                    );
                    fields.insert(
                        "abstention".into(),
                        found.abstention.map_or(Value::Null, json::s),
                    );
                }
                Ok(Value::Obj(fields))
            },
        )
        .map_err(|_| Error::Unavailable)??;
        tx.commit().map_err(|_| Error::Unavailable)?;
        Ok(result)
    }
}

fn unsigned(value: i64) -> Result<u64> {
    value.try_into().map_err(|_| Error::Unavailable)
}
