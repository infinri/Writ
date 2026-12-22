//! Read the M7 lexical generation admitted by the scoped knowledge policy owner.
use evidence_catalog::{DurableCatalog, ReadLimits, ReadPin, SourceWindows};
use rusqlite::{Connection, OpenFlags, OptionalExtension};
use std::{path::PathBuf, time::Duration};
use writ_kernel::{
    ids,
    json::{self, Value},
};
use writ_policy_management_lab::{
    knowledge::{Browse, KnowledgeBoundary, ProvenancePage},
    Error, Result, Scope,
};

pub const POLICY_SCHEMA: &str = concat!(
    include_str!("knowledge_policy.sql"),
    "\n",
    include_str!("source_metadata.sql"),
    "\n",
    include_str!("imports.sql"),
    "\n",
    include_str!("source_health.sql"),
    "\n",
    include_str!("source_lifecycle.sql"),
    "\n",
    include_str!("source_deletion.sql"),
    "\n",
    include_str!("source_purge.sql"),
    "\n",
    include_str!("knowledge_authority_ranks.sql")
);

pub struct KnowledgeReader {
    pub directory: PathBuf,
    pub policy: PathBuf,
}

enum Selection<'a> {
    Doctrine(&'a str, &'a str, usize),
    SourceNames(&'a str, usize),
    Search {
        query: &'a str,
        page: Option<Browse>,
    },
    Browse(Browse),
    Provenance(ProvenancePage),
}

impl KnowledgeBoundary for KnowledgeReader {
    fn doctrine_edges(&self, scope: &Scope, job: &str, node: &str, limit: usize) -> Result<Value> {
        self.selected(scope, Selection::Doctrine(job, node, limit))
    }
    fn search_sources(&self, scope: &Scope, term: &str, limit: usize) -> Result<Vec<Value>> {
        let value = self.selected(scope, Selection::SourceNames(term, limit))?;
        value
            .get("sources")
            .and_then(Value::as_arr)
            .map(<[Value]>::to_vec)
            .ok_or(Error::Unavailable)
    }
    fn read(&self, scope: &Scope, query: &str, inspect: bool) -> Result<Value> {
        let page = inspect.then_some(Browse {
            limit: 50,
            cursor: None,
        });
        self.selected(scope, Selection::Search { query, page })
    }

    fn inspect_candidates(&self, scope: &Scope, query: &str, page: Browse) -> Result<Value> {
        self.selected(
            scope,
            Selection::Search {
                query,
                page: Some(page),
            },
        )
    }

    fn provenance(&self, scope: &Scope, page: ProvenancePage) -> Result<Value> {
        self.selected(scope, Selection::Provenance(page))
    }

    fn browse(&self, scope: &Scope, request: Browse) -> Result<Value> {
        self.selected(scope, Selection::Browse(request))
    }
}

impl KnowledgeReader {
    fn selected(&self, scope: &Scope, operation: Selection<'_>) -> Result<Value> {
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
        if matches!(operation, Selection::SourceNames(..)) {
            let start = std::time::Instant::now();
            db.progress_handler(500, Some(move || start.elapsed() >= Duration::from_secs(1)))
                .map_err(|_| Error::Unavailable)?;
        }
        let tx = db.transaction().map_err(|_| Error::Unavailable)?;
        let metadata: (i64,i64,String) = tx.query_row(
            "SELECT application_id,user_version,journal_mode FROM pragma_application_id,pragma_user_version,pragma_journal_mode",
            [], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?))).map_err(|_| Error::Unavailable)?;
        // Rollback journaling orders the result against policy replacement or revocation.
        if metadata.0 != 1464553521
            || !matches!(metadata.1, 1..=5)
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
        let has_ranks: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='knowledge_authority_ranks')",
            [], |row| row.get(0),
        ).map_err(|_| Error::Unavailable)?;
        let mut windows = SourceWindows::default();
        let mut filter = Vec::new();
        let mut metadata_by_source = json::Map::new();
        let mut ranks_by_source = json::Map::new();
        {
            let select = if metadata.1 >= 2 {
                "SELECT s.source_ref,s.observed_from,s.observed_through,r.revision,r.metadata
                 FROM knowledge_sources s LEFT JOIN knowledge_metadata_revisions r
                 ON r.tenant=s.tenant AND r.project=s.project AND r.source_ref=s.source_ref
                 AND r.revision=(SELECT max(h.revision) FROM knowledge_metadata_revisions h
                    WHERE h.tenant=s.tenant AND h.project=s.project AND h.source_ref=s.source_ref)
                 WHERE s.tenant=?1 AND s.project=?2 AND (r.revision IS NULL OR EXISTS (
                    SELECT 1 FROM knowledge_classification_admissions a JOIN knowledge_publications p USING(tenant,project)
                    WHERE a.tenant=s.tenant AND a.project=s.project AND a.source_ref=s.source_ref
                    AND a.classification_revision=r.classification_revision AND a.policy_digest=p.policy_digest))
                 ORDER BY s.source_ref LIMIT 129"
            } else {
                "SELECT source_ref,observed_from,observed_through,NULL,NULL FROM knowledge_sources
                 WHERE tenant=?1 AND project=?2 ORDER BY source_ref LIMIT 129"
            };
            let lifecycle_sql;
            let select = if metadata.1 >= 3 {
                lifecycle_sql = select.replace(
                    "FROM knowledge_sources s",
                    "FROM knowledge_served_windows s",
                );
                &lifecycle_sql
            } else {
                select
            };
            let mut query_parameters = vec![
                rusqlite::types::Value::Text(scope.tenant.clone()),
                rusqlite::types::Value::Text(scope.project.clone()),
            ];
            let narrowed;
            let select = if let Selection::SourceNames(term, limit) = operation {
                let (order, predicate) = if metadata.1 >= 2 {
                    ("ORDER BY s.source_ref LIMIT 129","AND (instr(lower(s.source_ref),lower(?3))>0 OR instr(lower(json_extract(r.metadata,'$.title')),lower(?3))>0) ORDER BY s.source_ref LIMIT ?4")
                } else {
                    (
                        "ORDER BY source_ref LIMIT 129",
                        "AND instr(lower(source_ref),lower(?3))>0 ORDER BY source_ref LIMIT ?4",
                    )
                };
                narrowed = select.replace(order, predicate);
                query_parameters.extend([
                    rusqlite::types::Value::Text(term.into()),
                    rusqlite::types::Value::Integer(
                        i64::try_from(limit).map_err(|_| Error::InvalidRequest)?,
                    ),
                ]);
                &narrowed
            } else {
                select
            };
            let mut stmt = tx.prepare(select).map_err(|_| Error::Unavailable)?;
            let sources = stmt
                .query_map(rusqlite::params_from_iter(query_parameters), |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, i64>(2)?,
                        r.get::<_, Option<i64>>(3)?,
                        r.get::<_, Option<String>>(4)?,
                    ))
                })
                .map_err(|_| Error::Unavailable)?;
            for source in sources {
                let (name, first, last, version, metadata) =
                    source.map_err(|_| Error::Unavailable)?;
                if filter.len() == 128 {
                    return Err(Error::LimitExceeded);
                }
                let mut rank: Option<u8> = None;
                if let (Some(version), Some(metadata)) = (version, metadata) {
                    let fields =
                        json::parse(metadata.as_bytes()).map_err(|_| Error::Unavailable)?;
                    if let Some(level) = fields
                        .get("authority_level")
                        .and_then(Value::as_str)
                        .filter(|_| has_ranks)
                    {
                        rank = tx.query_row(
                            "SELECT authority_rank FROM knowledge_authority_ranks WHERE tenant=?1 AND project=?2 AND policy_digest=?3 AND authority_level=?4",
                            (&scope.tenant, &scope.project, &policy, level), |row| row.get(0),
                        ).optional().map_err(|_| Error::Unavailable)?;
                    }
                    metadata_by_source.insert(
                        name.clone(),
                        json::obj([("revision", Value::Int(version)), ("fields", fields)]),
                    );
                }
                windows
                    .insert_ranked(&name, unsigned(first)?, unsigned(last)?, rank.unwrap_or(0))
                    .map_err(|_| Error::Unavailable)?;
                if let Some(rank) = rank {
                    ranks_by_source.insert(name.clone(), Value::Int(rank.into()));
                }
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
                ]);
                let selection_stamp = |prior: Option<&str>, contract: &str, query: Option<&str>| {
                    let mut selection = fields.clone();
                    selection.insert("contract".into(), json::s(contract));
                    selection.insert("source_windows".into(), Value::Arr(filter.clone()));
                    selection.insert(
                        "source_metadata".into(),
                        Value::Obj(metadata_by_source.clone()),
                    );
                    if let Some(query) = query {
                        selection.insert("query".into(), json::s(query));
                        selection.insert(
                            "authority_ranks".into(),
                            Value::Obj(ranks_by_source.clone()),
                        );
                    }
                    let stamp =
                        json::Digest::of_bytes(Value::Obj(selection).to_json_text().as_bytes());
                    if prior.is_some_and(|cursor| cursor != stamp.as_str()) {
                        return Err(Error::RevisionConflict);
                    }
                    Ok(stamp)
                };
                match operation {
                    Selection::SourceNames(term, limit) => {
                        let term = term.to_ascii_lowercase();
                        let found = filter
                            .iter()
                            .filter_map(|row| {
                                let name = row.get("source")?.as_str()?;
                                let title = metadata_by_source
                                    .get(name)
                                    .and_then(|r| r.get("fields"))
                                    .and_then(|r| r.get("title"))
                                    .and_then(Value::as_str)
                                    .unwrap_or("");
                                (name.to_ascii_lowercase().contains(&term)
                                    || title.to_ascii_lowercase().contains(&term))
                                .then(|| json::obj([("source_ref", json::s(name))]))
                            })
                            .take(limit)
                            .collect();
                        fields.insert("sources".into(), Value::Arr(found));
                    }
                    Selection::Doctrine(job, node, limit) => {
                        fields.insert(
                            "doctrine".into(),
                            crate::doctrine::neighbors(&tx, scope, &reader, job, node, limit)?,
                        );
                    }
                    Selection::Provenance(page) => {
                        let stamp = selection_stamp(
                            page.selection.as_deref(),
                            "writ-knowledge-provenance/1",
                            Some(&page.digest),
                        )?;
                        let (items, next) = crate::imports::provenance(
                            &tx,
                            scope,
                            &reader,
                            &page.digest,
                            page.offset,
                            page.limit,
                        )?;
                        fields.insert("digest".into(), json::s(&page.digest));
                        fields.insert("provenance".into(), Value::Arr(items));
                        fields.insert(
                            "next_offset".into(),
                            next.map_or(Value::Null, |n| Value::Int(n as i64)),
                        );
                        fields.insert("selection_digest".into(), json::s(stamp.as_str()));
                    }
                    Selection::Browse(request) => {
                        let stamp = selection_stamp(
                            request.cursor.as_ref().map(|c| c.selection.as_str()),
                            "writ-knowledge-browse/1",
                            None,
                        )?;
                        let page = reader
                            .browse(
                                request.cursor.as_ref().map(|cursor| cursor.after.as_str()),
                                request.limit,
                            )
                            .map_err(|_| Error::InvalidRequest)?;
                        let documents = page
                            .items
                            .into_iter()
                            .map(|item| {
                                let (origins, _) = crate::imports::provenance(
                                    &tx,
                                    scope,
                                    &reader,
                                    item.digest.as_str(),
                                    0,
                                    1,
                                )?;
                                Ok(json::obj([
                                    (
                                        "import_origin",
                                        origins.into_iter().next().unwrap_or(Value::Null),
                                    ),
                                    ("digest", json::s(item.digest.as_str())),
                                    ("source", json::s(&item.source.source_ref)),
                                    (
                                        "source_metadata",
                                        metadata_by_source
                                            .get(&item.source.source_ref)
                                            .cloned()
                                            .unwrap_or(Value::Null),
                                    ),
                                    (
                                        "observed_at",
                                        json::s(&item.source.observed_at_unix_secs.to_string()),
                                    ),
                                    ("payload_bytes", Value::Int(item.payload_bytes as i64)),
                                    ("excerpt", item.excerpt.map_or(Value::Null, json::s)),
                                ]))
                            })
                            .collect::<Result<Vec<_>>>()?;
                        fields.insert("documents".into(), Value::Arr(documents));
                        fields.insert(
                            "next_after".into(),
                            page.next_after
                                .map_or(Value::Null, |id| json::s(id.as_str())),
                        );
                        fields.insert("selection_digest".into(), json::s(stamp.as_str()));
                    }
                    Selection::Search { query, page } => {
                        let inspect = page.is_some();
                        let found = if let Some(page) = &page {
                            let stamp = selection_stamp(
                                page.cursor.as_ref().map(|c| c.selection.as_str()),
                                "writ-knowledge-inspection/3",
                                Some(query),
                            )?;
                            let after = page.cursor.as_ref().map(|c| c.after.as_str());
                            let found = reader
                                .inspect_candidates(query, after, page.limit)
                                .map_err(|_| Error::InvalidRequest)?;
                            fields.insert("selection_digest".into(), json::s(stamp.as_str()));
                            fields.insert(
                                "next_after".into(),
                                found
                                    .next_candidate_after
                                    .map_or(Value::Null, |d| json::s(d.as_str())),
                            );
                            found
                        } else {
                            reader.inspect(query).map_err(|_| Error::InvalidRequest)?
                        };
                        let mut matches = Vec::new();
                        for hit in &found.matches {
                            let mut fields = json::Map::from([
                                ("digest".into(), json::s(hit.evidence.digest().as_str())),
                                ("score_micros".into(), Value::Int(hit.score_micros as i64)),
                                ("matched_terms".into(), Value::Int(hit.matched_terms as i64)),
                                (
                                    "matched_weight".into(),
                                    Value::Int(hit.matched_weight as i64),
                                ),
                            ]);
                            if !inspect {
                                let text = std::str::from_utf8(hit.evidence.payload())
                                    .map_err(|_| Error::Unavailable)?;
                                fields.insert("text".into(), json::s(text));
                                let (origins, _) = crate::imports::provenance(
                                    &tx,
                                    scope,
                                    &reader,
                                    hit.evidence.digest().as_str(),
                                    0,
                                    1,
                                )?;
                                fields.insert(
                                    "import_origin".into(),
                                    origins.into_iter().next().unwrap_or(Value::Null),
                                );
                            }
                            matches.push(Value::Obj(fields));
                        }
                        fields.insert(
                            "indexed_query_weight".into(),
                            found
                                .indexed_query_weight
                                .map_or(Value::Null, |n| Value::Int(n as i64)),
                        );
                        fields.insert("matches".into(), Value::Arr(matches));
                        fields.insert(
                            "query_weight".into(),
                            found
                                .query_weight
                                .map_or(Value::Null, |n| Value::Int(n as i64)),
                        );
                        if inspect {
                            let selected: std::collections::BTreeSet<_> = found
                                .matches
                                .iter()
                                .map(|hit| hit.evidence.digest().as_str())
                                .collect();
                            let mut candidates = Vec::with_capacity(found.candidates.len());
                            for hit in found.candidates {
                                let observation = windows
                                    .preferred_observation(hit.evidence)
                                    .ok_or(Error::Unavailable)?;
                                candidates.push(json::obj([
                                    ("digest", json::s(hit.evidence.digest().as_str())),
                                    ("score_micros", Value::Int(hit.score_micros as i64)),
                                    ("matched_terms", Value::Int(hit.matched_terms as i64)),
                                    ("matched_weight", Value::Int(hit.matched_weight as i64)),
                                    (
                                        "payload_bytes",
                                        Value::Int(hit.evidence.payload().len() as i64),
                                    ),
                                    ("source", json::s(&observation.source_ref)),
                                    (
                                        "observed_at",
                                        json::s(&observation.observed_at_unix_secs.to_string()),
                                    ),
                                    (
                                        "selected",
                                        Value::Bool(
                                            selected.contains(hit.evidence.digest().as_str()),
                                        ),
                                    ),
                                ]));
                            }
                            fields.insert("candidates".into(), Value::Arr(candidates));
                            let mut applied = Vec::with_capacity(filter.len());
                            for window in filter {
                                let Value::Obj(mut window) = window else {
                                    return Err(Error::Unavailable);
                                };
                                let source = window
                                    .get("source")
                                    .and_then(Value::as_str)
                                    .ok_or(Error::Unavailable)?;
                                let level = metadata_by_source
                                    .get(source)
                                    .and_then(|v| v.get("fields"))
                                    .and_then(|v| v.get("authority_level"))
                                    .cloned()
                                    .unwrap_or(Value::Null);
                                let rank =
                                    ranks_by_source.get(source).cloned().unwrap_or(Value::Null);
                                window.insert("authority_level".into(), level);
                                window.insert("authority_rank".into(), rank);
                                applied.push(Value::Obj(window));
                            }
                            fields.insert("source_windows".into(), Value::Arr(applied));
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
                    }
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
