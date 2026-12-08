//! The local source owner accepts bounded untrusted text and stages an M7
//! generation. A separate policy owner selects evidence for retrieval.
use evidence_catalog::{DurableCatalog, DurableError, Observation, ReadPin, Scope as CatalogScope};
use rusqlite::{
    params, Connection, OpenFlags, OptionalExtension, Transaction, TransactionBehavior,
};
use std::{
    collections::BTreeSet,
    fs,
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
    time::Duration,
};
use writ_kernel::{
    ids,
    json::{self, Digest, Map, Value},
};
use writ_policy_management_lab::{
    knowledge::{ImportBoundary, ImportRequest},
    Error, PinnedPrincipal, Realm, Result, Role, Scope,
};

pub const SCHEMA: &str = include_str!("imports.sql");
const MAX_FILES: i64 = 512;
const MAX_BYTES: i64 = 16 * 1024 * 1024;
const MAX_CHUNK: usize = 16 * 1024;
const MAX_CHUNKS: i64 = 4096;

pub struct ImportOwner {
    pub policy: PathBuf,
    pub current_catalog: Option<PathBuf>,
    pub stages: PathBuf,
}

pub(crate) fn database(_: rusqlite::Error) -> Error {
    Error::Unavailable
}
pub(crate) fn take_text(fields: &mut Map, name: &str, maximum: usize) -> Result<String> {
    match fields.remove(name) {
        Some(Value::Str(s))
            if !s.trim().is_empty() && s.len() <= maximum && !s.chars().any(char::is_control) =>
        {
            Ok(s)
        }
        _ => Err(Error::InvalidRequest),
    }
}
pub(crate) fn integer(fields: &mut Map, name: &str, max: i64) -> Result<i64> {
    fields
        .remove(name)
        .and_then(|v| v.as_int())
        .filter(|v| (0..=max).contains(v))
        .ok_or(Error::InvalidRequest)
}
pub(crate) fn digest(fields: &mut Map, name: &str) -> Result<String> {
    take_text(fields, name, 71).and_then(|v| {
        if ids::is_digest(&v) {
            Ok(v)
        } else {
            Err(Error::InvalidRequest)
        }
    })
}
pub(crate) fn empty(fields: &Map) -> Result<()> {
    if fields.is_empty() {
        Ok(())
    } else {
        Err(Error::InvalidRequest)
    }
}
fn source_path(path: &str) -> Result<()> {
    if path.contains('\\')
        || path.starts_with('/')
        || path.contains(':')
        || path
            .split('/')
            .any(|part| part.is_empty() || part.starts_with('.') || part.len() > 255)
    {
        return Err(Error::InvalidRequest);
    }
    let extension = Path::new(path)
        .extension()
        .and_then(|v| v.to_str())
        .map(str::to_ascii_lowercase);
    match extension.as_deref() {
        Some(
            "txt" | "md" | "rst" | "json" | "toml" | "yaml" | "yml" | "csv" | "rs" | "py" | "go"
            | "js" | "ts" | "c" | "h" | "cpp" | "java" | "html" | "css",
        ) => Ok(()),
        _ => Err(Error::InvalidRequest),
    }
}

struct Job {
    id: String,
    source: String,
    version: String,
    state: String,
    revision: i64,
    files: i64,
    bytes: i64,
    chunk_limit: i64,
    started: i64,
    base_revision: Option<i64>,
    base_digest: Option<String>,
    base_generation: Option<i64>,
    result: Option<String>,
}

fn get(tx: &Transaction<'_>, scope: &Scope, subject: &str, id: &str) -> Result<Job> {
    tx.query_row(
        "SELECT job, source, source_version, state, revision, expected_files,
                expected_bytes, started, base_checkpoint, base_digest, base_generation,
                result, chunk_limit
            FROM knowledge_import_jobs
            WHERE job=? AND tenant=? AND project=?
                AND subject=?",
        params![id, scope.tenant, scope.project, subject],
        |r| {
            Ok(Job {
                id: r.get(0)?,
                source: r.get(1)?,
                version: r.get(2)?,
                state: r.get(3)?,
                revision: r.get(4)?,
                files: r.get(5)?,
                bytes: r.get(6)?,
                started: r.get(7)?,
                base_revision: r.get(8)?,
                base_digest: r.get(9)?,
                base_generation: r.get(10)?,
                result: r.get(11)?,
                chunk_limit: r.get(12)?,
            })
        },
    )
    .optional()
    .map_err(database)?
    .ok_or(Error::NotFound)
}
fn progress(tx: &Transaction<'_>, job: &Job) -> Result<Value> {
    let (files, chunks, bytes): (i64, i64, i64) = tx
        .query_row(
            "SELECT count(DISTINCT path), count(*), coalesce(sum(byte_count),0) FROM
                knowledge_import_chunks WHERE job=?",
            [&job.id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .map_err(database)?;
    Ok(json::obj([
        ("job", json::s(&job.id)),
        ("source", json::s(&job.source)),
        ("source_version", json::s(&job.version)),
        ("state", json::s(&job.state)),
        ("revision", Value::Int(job.revision)),
        ("expected_files", Value::Int(job.files)),
        ("expected_bytes", Value::Int(job.bytes)),
        ("max_chunk_bytes", Value::Int(job.chunk_limit)),
        ("uploaded_files", Value::Int(files)),
        ("chunks", Value::Int(chunks)),
        ("uploaded_bytes", Value::Int(bytes)),
        (
            "result",
            job.result
                .as_ref()
                .map(|s| json::parse(s.as_bytes()))
                .transpose()
                .map_err(|_| Error::Unavailable)?
                .unwrap_or(Value::Null),
        ),
    ]))
}

fn start(
    catalog: Option<&Path>,
    tx: &Transaction<'_>,
    scope: &Scope,
    subject: &str,
    job: &str,
    fields: &mut Map,
) -> Result<()> {
    let source = take_text(fields, "source", 256)?;
    let version = take_text(fields, "source_version", 256)?;
    let kind = take_text(fields, "kind", 10)?;
    let files = integer(fields, "expected_files", MAX_FILES)?;
    let bytes = integer(fields, "expected_bytes", MAX_BYTES)?;
    empty(fields)?;
    if files == 0
        || kind == "document" && files != 1
        || !matches!(kind.as_str(), "document" | "repository")
    {
        return Err(Error::InvalidRequest);
    }
    let exists: bool = tx
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM knowledge_import_jobs WHERE tenant=? AND
                project=? AND source=? AND source_version=? AND state!='cancelled')",
            params![scope.tenant, scope.project, source, version],
            |r| r.get(0),
        )
        .map_err(database)?;
    if exists {
        return Err(Error::RevisionConflict);
    }
    let pending: i64 = tx
        .query_row(
            "SELECT count(*) FROM knowledge_import_jobs WHERE tenant=? AND project=?
                AND subject=? AND state='uploading'",
            params![scope.tenant, scope.project, subject],
            |r| r.get(0),
        )
        .map_err(database)?;
    if pending >= 8 {
        return Err(Error::LimitExceeded);
    }
    let pin: Option<(i64, String, i64)> = tx
        .query_row(
            "SELECT checkpoint_revision, checkpoint_digest, generation FROM
                knowledge_publications WHERE tenant=? AND project=?",
            params![scope.tenant, scope.project],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()
        .map_err(database)?;
    let chunk_limit = if let Some((revision, digest, generation)) = &pin {
        let base = catalog
            .filter(|p| p.is_absolute())
            .ok_or(Error::Unavailable)?;
        let limit = DurableCatalog::import_payload_limit(
            base,
            ReadPin {
                scope: CatalogScope {
                    tenant: &scope.tenant,
                    project: &scope.project,
                },
                checkpoint_revision: (*revision).try_into().map_err(|_| Error::Unavailable)?,
                checkpoint_digest: digest.as_str(),
                generation: (*generation).try_into().map_err(|_| Error::Unavailable)?,
            },
        )
        .map_err(|_| Error::Unavailable)?;
        MAX_CHUNK.min(limit)
    } else {
        MAX_CHUNK
    };
    if bytes > 0 && (chunk_limit == 0 || bytes > chunk_limit as i64 * MAX_CHUNKS) {
        return Err(Error::LimitExceeded);
    }
    tx.execute(
        "INSERT INTO knowledge_import_jobs(job, tenant, project, subject, source,
                source_version, kind, expected_files, expected_bytes, started, state,
                revision, chunk_limit, base_checkpoint, base_digest, base_generation)
            VALUES(?, ?, ?,
                ?, ?, ?, ?, ?, ?, unixepoch(),'uploading',1, ?, ?, ?, ?)",
        params![
            job,
            scope.tenant,
            scope.project,
            subject,
            source,
            version,
            kind,
            files,
            bytes,
            chunk_limit as i64,
            pin.as_ref().map(|p| p.0),
            pin.as_ref().map(|p| &p.1),
            pin.as_ref().map(|p| p.2)
        ],
    )
    .map_err(database)?;
    Ok(())
}

fn upload(tx: &Transaction<'_>, job: &Job, fields: &mut Map) -> Result<()> {
    let path = take_text(fields, "path", 1024)?;
    source_path(&path)?;
    let offset = integer(fields, "offset", MAX_BYTES)?;
    let file_size = integer(fields, "file_bytes", MAX_BYTES)?;
    let file_digest = digest(fields, "file_digest")?;
    let Some(Value::Str(text)) = fields.remove("text") else {
        return Err(Error::InvalidRequest);
    };
    empty(fields)?;
    let len = text.len() as i64;
    if len > job.chunk_limit
        || text.contains('\0')
        || len == 0 && file_size != 0
        || offset + len > file_size
    {
        return Err(Error::InvalidRequest);
    }
    let (files, chunks, uploaded): (i64, i64, i64) = tx
        .query_row(
            "SELECT count(DISTINCT path), count(*), coalesce(sum(byte_count),0) FROM
                knowledge_import_chunks WHERE job=?",
            [&job.id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .map_err(database)?;
    let tail: Option<(i64, i64, String)> = tx
        .query_row(
            "SELECT offset+byte_count, file_size, file_digest FROM
                knowledge_import_chunks WHERE job=? AND path=? ORDER BY offset DESC
                LIMIT 1",
            params![job.id, path],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()
        .map_err(database)?;
    match tail {
        Some((end, size, sha))
            if end != offset || end == size || size != file_size || sha != file_digest =>
        {
            return Err(Error::RevisionConflict)
        }
        None if offset != 0 => return Err(Error::RevisionConflict),
        None if files >= job.files => return Err(Error::LimitExceeded),
        _ => {}
    }
    if uploaded + len > job.bytes || file_size > job.bytes || chunks >= MAX_CHUNKS {
        return Err(Error::LimitExceeded);
    }
    let chunk = Digest::of_bytes(text.as_bytes());
    tx.execute(
        "INSERT INTO knowledge_import_chunks VALUES(?,?,?,?,?,?,?,?)",
        params![
            job.id,
            path,
            offset,
            file_size,
            file_digest,
            chunk.as_str(),
            len,
            text.as_bytes()
        ],
    )
    .map_err(database)?;
    Ok(())
}

fn contents(tx: &Transaction<'_>, job: &Job) -> Result<Vec<(Vec<u8>, Observation)>> {
    let mut stmt = tx
        .prepare(
            "SELECT path, offset, file_size, file_digest, digest, payload FROM
                knowledge_import_chunks WHERE job=? ORDER BY path, offset",
        )
        .map_err(database)?;
    let mut rows = stmt.query([&job.id]).map_err(database)?;
    let mut files = 0;
    let mut bytes = 0;
    let mut last: Option<(String, i64, String)> = None;
    let mut current = Vec::new();
    let mut records = Vec::new();
    let source = format!("import/{}", job.id);
    let check_file = |head: &Option<(String, i64, String)>, data: &[u8]| {
        if head.as_ref().is_some_and(|(_, size, sha)| {
            *size != data.len() as i64 || Digest::of_bytes(data).as_str() != sha
        }) {
            Err(Error::InvalidRequest)
        } else {
            Ok(())
        }
    };
    while let Some(row) = rows.next().map_err(database)? {
        let path: String = row.get(0).map_err(database)?;
        let offset: i64 = row.get(1).map_err(database)?;
        if last
            .as_ref()
            .is_none_or(|(previous, _, _)| previous != &path)
        {
            check_file(&last, &current)?;
            current.clear();
            last = Some((
                path,
                row.get(2).map_err(database)?,
                row.get(3).map_err(database)?,
            ));
            files += 1;
        }
        let expected: String = row.get(4).map_err(database)?;
        let payload: Vec<u8> = row.get(5).map_err(database)?;
        if current.len() as i64 != offset
            || payload.len() > MAX_CHUNK
            || Digest::of_bytes(&payload).as_str() != expected
        {
            return Err(Error::Unavailable);
        }
        bytes += payload.len() as i64;
        if files > job.files || bytes > job.bytes || records.len() >= MAX_CHUNKS as usize {
            return Err(Error::LimitExceeded);
        }
        current.extend_from_slice(&payload);
        records.push((
            payload,
            Observation {
                source_ref: source.clone(),
                observed_at_unix_secs: job.started.try_into().map_err(|_| Error::Unavailable)?,
            },
        ));
    }
    check_file(&last, &current)?;
    if files != job.files || bytes != job.bytes {
        return Err(Error::RevisionConflict);
    }
    Ok(records)
}

pub(crate) fn private_directory(path: &Path) -> Result<()> {
    let m = fs::symlink_metadata(path).map_err(|_| Error::Unavailable)?;
    if !path.is_absolute()
        || !m.is_dir()
        || m.uid() != rustix::process::geteuid().as_raw()
        || m.mode() & 0o077 != 0
    {
        return Err(Error::Unavailable);
    }
    Ok(())
}

struct IndexFailure(Error, &'static str);

impl From<Error> for IndexFailure {
    fn from(error: Error) -> Self {
        Self(error, "STAGE_UNAVAILABLE")
    }
}

impl From<DurableError> for IndexFailure {
    fn from(error: DurableError) -> Self {
        let code = match error {
            DurableError::CheckpointMismatch { .. } | DurableError::StaleRevision { .. } => {
                "BASE_CHECKPOINT_MISMATCH"
            }
            DurableError::CheckpointLimit => "CHECKPOINT_SIZE_LIMIT",
            DurableError::Generation(_) => "GENERATION_INVALID",
            DurableError::CommitUncertain { .. } => "CHECKPOINT_SYNC_UNCERTAIN",
            DurableError::InvalidCheckpoint | DurableError::Catalog(_) => "EVIDENCE_INTEGRITY",
            DurableError::Io(_) => "CHECKPOINT_IO",
            _ => "CHECKPOINT_UNAVAILABLE",
        };
        Self(Error::Unavailable, code)
    }
}

fn refresh_sources(
    tx: &Transaction<'_>,
    scope: &Scope,
    id: &str,
    reference: &str,
    source: &str,
    kind: &str,
) -> Result<()> {
    let row: Option<(String, String)> = tx
        .query_row(
            "SELECT source_kind,source
            FROM knowledge_served_windows
            WHERE tenant=? AND project=? AND source_ref=?",
            params![scope.tenant, scope.project, reference],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()
        .map_err(database)?;
    let (source_kind, current) = row.ok_or(Error::NotFound)?;
    if current != source {
        return Err(Error::RevisionConflict);
    }
    if let Some(predecessor) = reference
        .strip_prefix("import/")
        .filter(|v| ids::is_digest(v))
    {
        let old_kind: Option<String> = tx
            .query_row(
                "SELECT kind FROM knowledge_import_jobs WHERE job=? AND tenant=? AND project=?",
                params![predecessor, scope.tenant, scope.project],
                |r| r.get(0),
            )
            .optional()
            .map_err(database)?;
        if old_kind.is_some_and(|k| k != kind) {
            return Err(Error::RevisionConflict);
        }
    }
    tx.execute(
        "INSERT INTO knowledge_refresh_roots VALUES(?,?,?,?)",
        params![id, source_kind, source, reference],
    )
    .map_err(database)?;
    tx.execute("INSERT INTO knowledge_refresh_sources(job,source_ref)
        SELECT ?, 'import/' || j.job
        FROM knowledge_import_jobs j
        LEFT JOIN knowledge_refresh_roots v ON j.job=v.job
        WHERE j.tenant=? AND j.project=? AND j.source=? AND j.state='indexed' AND coalesce(v.source_kind,'import')=?",
        params![id,scope.tenant,scope.project,source,source_kind]).map_err(database)?;
    if source_kind == "legacy" {
        tx.execute("INSERT INTO knowledge_refresh_sources VALUES(?,?) ON CONFLICT(job,source_ref) DO NOTHING",params![id,source]).map_err(database)?;
    }
    Ok(())
}

impl ImportOwner {
    fn directory(&self, job: &Job) -> Result<PathBuf> {
        private_directory(&self.stages)?;
        if !ids::is_digest(&job.id) {
            return Err(Error::Unavailable);
        }
        Ok(self.stages.join(&job.id[7..]))
    }

    fn finish(
        &self,
        tx: &Transaction<'_>,
        scope: &Scope,
        job: &Job,
        preview: bool,
    ) -> std::result::Result<Value, IndexFailure> {
        let records = contents(tx, job).map_err(|e| {
            IndexFailure(
                e,
                match e {
                    Error::InvalidRequest => "FILE_DIGEST_MISMATCH",
                    Error::RevisionConflict => "UPLOAD_INCOMPLETE",
                    Error::LimitExceeded => "UPLOAD_LIMIT",
                    _ => "CHUNK_INTEGRITY_OR_STORE_UNAVAILABLE",
                },
            )
        })?;
        let source_ref = format!("import/{}", job.id);
        if preview {
            return Ok(json::obj([
                ("chunks", Value::Int(records.len() as i64)),
                ("source_ref", json::s(&source_ref)),
                ("admitted", Value::Bool(false)),
            ]));
        }
        let directory = self.directory(job)?;
        match fs::DirBuilder::new().mode(0o700).create(&directory) {
            Ok(()) => {}
            Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(_) => return Err(Error::Unavailable.into()),
        }
        private_directory(&directory)?;
        let scope = CatalogScope {
            tenant: &scope.tenant,
            project: &scope.project,
        };
        let base = match (
            job.base_revision,
            job.base_digest.as_deref(),
            job.base_generation,
        ) {
            (Some(revision), Some(digest), Some(generation)) => Some((
                self.current_catalog
                    .as_deref()
                    .filter(|p| p.is_absolute())
                    .ok_or(Error::Unavailable)?,
                ReadPin {
                    scope,
                    checkpoint_revision: revision.try_into().map_err(|_| Error::Unavailable)?,
                    checkpoint_digest: digest,
                    generation: generation.try_into().map_err(|_| Error::Unavailable)?,
                },
            )),
            (None, None, None) => None,
            _ => return Err(Error::Unavailable.into()),
        };
        let mut retired = BTreeSet::new();
        let available: bool = tx
            .query_row(
                "SELECT EXISTS(SELECT 1
            FROM sqlite_schema
            WHERE type='table' AND name='knowledge_refresh_sources')",
                [],
                |r| r.get(0),
            )
            .map_err(database)?;
        if available {
            let mut query = tx
                .prepare("SELECT source_ref FROM knowledge_refresh_sources WHERE job=?")
                .map_err(database)?;
            let list = query
                .query_map([&job.id], |row| row.get::<_, String>(0))
                .map_err(database)?;
            for item in list {
                retired.insert(item.map_err(database)?);
            }
        }
        let (revision, digest, generation) = DurableCatalog::prepare_source_version(
            &directory, scope, base, records, MAX_CHUNK, &retired,
        )?;
        fs::File::open(&self.stages)
            .and_then(|f| f.sync_all())
            .map_err(|_| Error::Unavailable)?;
        Ok(json::obj([
            ("slot", json::s(&job.id[7..])),
            ("source_ref", json::s(&source_ref)),
            ("observed_at", Value::Int(job.started)),
            ("checkpoint_revision", json::s(&revision.to_string())),
            ("checkpoint_digest", json::s(digest.as_str())),
            ("generation", json::s(&generation.to_string())),
            ("admitted", Value::Bool(false)),
        ]))
    }

    fn cancel(&self, tx: &Transaction<'_>, job: &Job, preview: bool) -> Result<()> {
        // Only a still-uploading, unreceipted job can own an abandoned stage.
        let dir = self.directory(job)?;
        if !preview && dir.try_exists().map_err(|_| Error::Unavailable)? {
            private_directory(&dir)?;
            for entry in ["catalog.staging", "catalog.checkpoint", "catalog.lock"] {
                match fs::remove_file(dir.join(entry)) {
                    Ok(()) => {}
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                    Err(_) => return Err(Error::Unavailable),
                }
            }
            fs::remove_dir(&dir).map_err(|_| Error::Unavailable)?;
            fs::File::open(&self.stages)
                .and_then(|f| f.sync_all())
                .map_err(|_| Error::Unavailable)?;
        }
        tx.execute("DELETE FROM knowledge_import_chunks WHERE job=?", [&job.id])
            .map_err(database)?;
        Ok(())
    }
}

impl ImportBoundary for ImportOwner {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: ImportRequest,
    ) -> Result<Value> {
        let refresh = request.operation.starts_with("knowledge.refresh.");
        let action = request
            .operation
            .rsplit('.')
            .next()
            .ok_or(Error::InvalidRequest)?;
        let required_role = if refresh {
            Role::Operator
        } else {
            Role::KnowledgeCurator
        };
        let principal = guard.principal();
        if principal.realm != Realm::Management
            || !guard.still_valid()
            || !principal
                .grants
                .iter()
                .any(|g| g.scope == *scope && g.role == required_role)
        {
            return Err(Error::Unauthorized);
        }
        if !self.policy.is_absolute() {
            return Err(Error::Unavailable);
        }
        let mut db = Connection::open_with_flags(
            &self.policy,
            OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(database)?;
        db.busy_timeout(Duration::from_millis(500))
            .map_err(database)?;
        db.execute_batch(
            "PRAGMA foreign_keys=ON; PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL",
        )
        .map_err(database)?;
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(database)?;
        let (app, version, mode): (i64, i64, String) = tx
            .query_row(
                "SELECT application_id, user_version, journal_mode FROM
                pragma_application_id, pragma_user_version, pragma_journal_mode",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .map_err(database)?;
        if app != 1464553521
            || !matches!(version, 2..=4)
            || !matches!(mode.as_str(), "delete" | "truncate" | "persist")
        {
            return Err(Error::Unavailable);
        }
        let subject = &principal.subject;
        let scope_value = json::obj([
            ("tenant", json::s(&scope.tenant)),
            ("project", json::s(&scope.project)),
        ]);
        let mut fields = request.fields;
        if refresh && !matches!(version, 3 | 4) {
            return Err(Error::Unavailable);
        }
        let purpose = |job: &str| -> Result<()> {
            let is_refresh = if version >= 3 {
                tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM knowledge_refresh_sources WHERE job=?)",
                    [job],
                    |r| r.get(0),
                )
                .map_err(database)?
            } else {
                false
            };
            if is_refresh == refresh {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        };
        if action == "status" {
            let id = digest(&mut fields, "job")?;
            empty(&fields)?;
            let job = get(&tx, scope, subject, &id)?;
            purpose(&id)?;
            return Ok(json::obj([
                ("advisory", Value::Bool(true)),
                ("scope", scope_value),
                ("job", progress(&tx, &job)?),
            ]));
        }
        let intent = json::obj([
            ("scope", scope_value.clone()),
            ("subject", json::s(subject)),
            ("operation", json::s(&request.operation)),
            ("fields", Value::Obj(fields.clone())),
        ]);
        let binding = Digest::of_bytes(intent.to_json_text().as_bytes());
        let key = take_text(&mut fields, "idempotency_key", 64)?;
        if !key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_'))
        {
            return Err(Error::InvalidRequest);
        }
        let expected = integer(&mut fields, "expected_revision", json::MAX_SAFE_INTEGER - 1)?;
        let existing: Option<(String, String)> = tx
            .query_row(
                "SELECT request_digest, receipt FROM knowledge_import_audit WHERE
                tenant=? AND project=? AND subject=? AND request_key=?",
                params![scope.tenant, scope.project, subject, key],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .map_err(database)?;
        if let Some((prior, receipt)) = existing {
            if prior != binding.as_str() {
                return Err(Error::IdempotencyConflict);
            }
            if !request.preview {
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                return json::parse(receipt.as_bytes()).map_err(|_| Error::Unavailable);
            }
        }
        let id = if action == "start" {
            if expected != 0 {
                return Err(Error::RevisionConflict);
            }
            let predecessor = if refresh {
                let reference = take_text(&mut fields, "predecessor_ref", 4096)?;
                let source = fields
                    .get("source")
                    .and_then(Value::as_str)
                    .ok_or(Error::InvalidRequest)?
                    .to_owned();
                let kind = fields
                    .get("kind")
                    .and_then(Value::as_str)
                    .ok_or(Error::InvalidRequest)?
                    .to_owned();
                Some((reference, source, kind))
            } else {
                None
            };
            start(
                self.current_catalog.as_deref(),
                &tx,
                scope,
                subject,
                binding.as_str(),
                &mut fields,
            )?;
            if let Some((reference, source, kind)) = predecessor {
                refresh_sources(&tx, scope, binding.as_str(), &reference, &source, &kind)?;
            }
            binding.to_string()
        } else {
            let id = digest(&mut fields, "job")?;
            let job = get(&tx, scope, subject, &id)?;
            purpose(&id)?;
            if job.revision != expected || job.state != "uploading" {
                return Err(Error::RevisionConflict);
            }
            match action {
                "upload" => {
                    upload(&tx, &job, &mut fields)?;
                }
                "cancel" => {
                    empty(&fields)?;
                    self.cancel(&tx, &job, request.preview)?;
                    tx.execute(
                        "UPDATE knowledge_import_jobs SET state='cancelled' WHERE job=?",
                        [&id],
                    )
                    .map_err(database)?;
                }
                "finish" => {
                    empty(&fields)?;
                    let staged = match self.finish(&tx, scope, &job, request.preview) {
                        Ok(staged) => staged,
                        Err(IndexFailure(error, code)) => {
                            if !request.preview && guard.still_valid() {
                                let available: bool = tx
                                    .query_row(
                                        "SELECT EXISTS(SELECT 1
                                        FROM sqlite_schema
                                        WHERE type='table' AND name='knowledge_index_failures')",
                                        [],
                                        |row| row.get(0),
                                    )
                                    .map_err(database)?;
                                if available {
                                    tx.execute("INSERT INTO knowledge_index_failures(job,revision,at,error,request_digest)
                                        VALUES(?,?,unixepoch(),?,?)
                                        ON CONFLICT(job,revision,request_digest,error) DO NOTHING",
                                        params![id,job.revision,code,binding.as_str()]).map_err(database)?;
                                    tx.commit().map_err(database)?;
                                }
                            }
                            return Err(error);
                        }
                    };
                    tx.execute(
                        "UPDATE knowledge_import_jobs SET state='indexed', result=? WHERE job=?",
                        params![staged.to_json_text(), id],
                    )
                    .map_err(database)?;
                    tx.execute(
                        "UPDATE knowledge_import_chunks SET payload=NULL WHERE job=?",
                        [&id],
                    )
                    .map_err(database)?;
                }
                _ => return Err(Error::InvalidRequest),
            }
            tx.execute(
                "UPDATE knowledge_import_jobs SET revision=revision+1 WHERE job=?",
                [&id],
            )
            .map_err(database)?;
            id
        };
        let job = get(&tx, scope, subject, &id)?;
        let status = progress(&tx, &job)?;
        if request.preview {
            return Ok(json::obj([
                ("preview", Value::Bool(true)),
                ("scope", scope_value),
                ("job", status),
            ]));
        }
        let seq: i64 = tx
            .query_row(
                "SELECT coalesce(max(seq),0)+1 FROM knowledge_import_audit",
                [],
                |r| r.get(0),
            )
            .map_err(database)?;
        if seq > json::MAX_SAFE_INTEGER {
            return Err(Error::LimitExceeded);
        }
        let receipt = json::obj([
            ("scope", scope_value),
            ("job", status),
            ("request_digest", json::s(binding.as_str())),
            ("audit_sequence", Value::Int(seq)),
        ]);
        tx.execute(
            "INSERT INTO knowledge_import_audit VALUES(?, ?, ?, ?, ?, ?, ?, ?,
                unixepoch(), ?)",
            params![
                seq,
                scope.tenant,
                scope.project,
                subject,
                key,
                binding.as_str(),
                id,
                request.operation,
                receipt.to_json_text()
            ],
        )
        .map_err(database)?;
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(database)?;
        Ok(receipt)
    }
}

/// Resolve the immutable import manifest only for observations returned by the
/// current selected reader. The tuple binds the job, scope, time and chunk bytes.
pub(crate) fn provenance(
    tx: &Transaction<'_>,
    scope: &Scope,
    reader: &evidence_catalog::ScopedReader<'_>,
    digest: &str,
    offset: usize,
    limit: usize,
) -> Result<(Vec<Value>, Option<usize>)> {
    let observations = reader
        .selected_observations(digest)
        .map_err(|_| Error::NotFound)?;
    let mut remaining = offset;
    let mut result = Vec::new();
    for obs in observations {
        let Some(job) = obs
            .source_ref
            .strip_prefix("import/")
            .filter(|s| ids::is_digest(s))
        else {
            continue;
        };
        let at: i64 = obs
            .observed_at_unix_secs
            .try_into()
            .map_err(|_| Error::Unavailable)?;
        // Older catalogs have no authenticated import producer or job rows.
        let installed: bool = tx
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND
                name='knowledge_import_jobs')",
                [],
                |r| r.get(0),
            )
            .map_err(database)?;
        if !installed {
            break;
        }
        let owner: Option<(String, String, String)> = tx
            .query_row(
                "SELECT source, source_version, subject FROM knowledge_import_jobs WHERE
                tenant=? AND project=? AND job=? AND started=? AND state='indexed'",
                params![scope.tenant, scope.project, job, at],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .optional()
            .map_err(database)?;
        let Some((source, version, subject)) = owner else {
            continue;
        };
        let count: i64 = tx
            .query_row(
                "SELECT count(*) FROM knowledge_import_chunks WHERE job=? AND digest=?",
                params![job, digest],
                |r| r.get(0),
            )
            .map_err(database)?;
        let count = usize::try_from(count).map_err(|_| Error::Unavailable)?;
        if remaining >= count {
            remaining -= count;
            continue;
        }
        let mut stmt = tx
            .prepare(
                "SELECT path, offset, file_digest, byte_count FROM
                knowledge_import_chunks WHERE job=? AND digest=? ORDER BY path, offset
                LIMIT ? OFFSET ?",
            )
            .map_err(database)?;
        let mut rows = stmt
            .query(params![
                job,
                digest,
                (limit + 1 - result.len()) as i64,
                remaining as i64
            ])
            .map_err(database)?;
        remaining = 0;
        while let Some(row) = rows.next().map_err(database)? {
            if result.len() == limit {
                return Ok((result, Some(offset + limit)));
            }
            let (path, position, file, bytes): (String, i64, String, i64) = (
                row.get(0).map_err(database)?,
                row.get(1).map_err(database)?,
                row.get(2).map_err(database)?,
                row.get(3).map_err(database)?,
            );
            result.push(json::obj([
                ("source", json::s(&source)),
                ("source_version", json::s(&version)),
                ("job", json::s(job)),
                ("importer", json::s(&subject)),
                ("file", json::s(&path)),
                ("file_digest", json::s(&file)),
                ("offset", Value::Int(position)),
                ("bytes", Value::Int(bytes)),
                ("chunk_digest", json::s(digest)),
            ]));
        }
    }
    if remaining != 0 || result.is_empty() && offset != 0 {
        return Err(Error::InvalidRequest);
    }
    Ok((result, None))
}
