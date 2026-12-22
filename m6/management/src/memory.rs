//! Scoped advisory Recall metadata reads through the configured local Recall authority.
use std::{
    io::{ErrorKind, Read},
    path::PathBuf,
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};

use crate::{Error, Result, Scope};
use writ_kernel::json::{self, Value};

/// Service-selected executable, Recall installation and single-scope store.
pub struct MemoryReader {
    pub python: PathBuf,
    pub modules: PathBuf,
    pub database: PathBuf,
    pub scope: Scope,
    pub generation: String,
    pub max_state_bytes: usize,
}

pub(crate) enum MemoryRead {
    Inspect(String),
    List {
        limit: i64,
        cursor: Option<(String, i64)>,
        query: Option<String>,
    },
}

impl MemoryReader {
    pub(crate) fn read(&self, scope: &Scope, query: MemoryRead) -> Result<Value> {
        if scope != &self.scope {
            return Err(Error::NotFound);
        }
        if !self.python.is_absolute()
            || !self.modules.is_absolute()
            || !self.database.is_absolute()
            || self.max_state_bytes == 0
        {
            return Err(Error::Unavailable);
        }
        // The isolated interpreter imports from the installed owner directory.
        // No caller credential or process environment is passed to Recall.
        let mut command = Command::new(&self.python);
        command.env_clear().args(["-I", "-S", "-B", "-c",
            "import os,sys; os.closerange(3, 2147483647); sys.path.insert(0,sys.argv.pop(1)); from inspect_memory import main; sys.exit(main())"])
            .arg(&self.modules).arg(&self.database).arg(&scope.tenant).arg(&scope.project)
            .arg(&self.generation).arg(self.max_state_bytes.to_string());
        let contract = match query {
            MemoryRead::Inspect(id) => {
                command.arg("--").arg(id);
                "writ-recall-memory-inspection/1"
            }
            MemoryRead::List {
                limit,
                cursor,
                query,
            } => {
                command.arg("--list").arg(limit.to_string());
                let search = query.is_some();
                if let Some(term) = query {
                    command.arg(format!("--query={term}"));
                }
                if let Some((after, revision)) = cursor {
                    command
                        .arg("--after")
                        .arg(after)
                        .arg("--expected-revision")
                        .arg(revision.to_string());
                }
                if search {
                    "writ-recall-visible-identifiers/1"
                } else {
                    "writ-recall-memory-list/1"
                }
            }
        };
        let mut child = command
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| Error::Unavailable)?;
        let result = bounded_output(&mut child);
        if result.is_err() {
            let _ = child.kill();
            // The caller may hold a rollback-journal grant pin. Reaping an
            // unresponsive child must never extend that pin past the deadline.
            let _ = std::thread::Builder::new()
                .name("recall-reaper".to_owned())
                .spawn(move || child.wait());
        }
        let raw = result?;
        let report = json::parse(&raw).map_err(|_| Error::Unavailable)?;
        let binding = report.get("binding").ok_or(Error::Unavailable)?;
        let selected = binding.get("scope").ok_or(Error::Unavailable)?;
        if report.get("contract").and_then(Value::as_str) != Some(contract)
            || report.get("advisory").and_then(Value::as_bool) != Some(true)
            || binding.get("store_id").and_then(Value::as_str) != Some(self.generation.as_str())
            || selected.get("tenant").and_then(Value::as_str) != Some(scope.tenant.as_str())
            || selected.get("project").and_then(Value::as_str) != Some(scope.project.as_str())
        {
            return Err(Error::Unavailable);
        }
        Ok(report)
    }
}

fn bounded_output(child: &mut Child) -> Result<Vec<u8>> {
    const MAX_REPORT: usize = 256 * 1024;
    let mut stdout = child.stdout.take().ok_or(Error::Unavailable)?;
    let flags = rustix::fs::fcntl_getfl(&stdout).map_err(|_| Error::Unavailable)?;
    rustix::fs::fcntl_setfl(&stdout, flags | rustix::fs::OFlags::NONBLOCK)
        .map_err(|_| Error::Unavailable)?;
    let deadline = Instant::now() + Duration::from_secs(2);
    let mut report = Vec::new();
    let mut chunk = [0; 8192];
    while Instant::now() < deadline {
        match stdout.read(&mut chunk) {
            Ok(0) => {
                if let Some(status) = child.try_wait().map_err(|_| Error::Unavailable)? {
                    return if status.success() {
                        Ok(report)
                    } else {
                        Err(Error::Unavailable)
                    };
                }
            }
            Ok(size) if size <= MAX_REPORT - report.len() => {
                report.extend_from_slice(&chunk[..size]);
                continue;
            }
            Err(error) if error.kind() == ErrorKind::WouldBlock => {}
            _ => return Err(Error::Unavailable),
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    Err(Error::Unavailable)
}

pub struct Visibility {
    pub memory_id: String,
    pub archived: bool,
    pub commit: Option<VisibilityCommit>,
}

pub struct VisibilityCommit {
    pub expected_revision: i64,
    pub head_revision: i64,
    pub evidence_sha256: String,
    pub operation_id: String,
}

pub enum RemovalPhase {
    Schedule,
    Undo,
    Finalize,
}

pub struct ConsentedRecord {
    pub memory_id: String,
    pub admission_id: String,
    pub candidate: String,
    pub commit: Option<VisibilityCommit>,
}

/// An independently authorized successor of an existing memory.
pub type Correction = ConsentedRecord;

pub struct Removal {
    pub phase: RemovalPhase,
    pub memory_id: String,
    pub commit: Option<VisibilityCommit>,
}

/// The reviewed operation whose original steward requests its committed receipt.
pub enum StewardAction {
    Visibility(Visibility),
    Removal(Removal),
    Correction(Correction),
    Capture(ConsentedRecord),
}

/// The caller retains the scoped credential and grant snapshot through the entire call.
pub trait MemoryLifecycle {
    /// Look up a matching committed action without executing a mutation.
    fn receipt(
        &self,
        _scope: &Scope,
        _guard: &dyn crate::PinnedPrincipal,
        _action: StewardAction,
    ) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn capture(
        &self,
        _scope: &Scope,
        _guard: &dyn crate::PinnedPrincipal,
        _request: ConsentedRecord,
    ) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn correction(
        &self,
        _scope: &Scope,
        _guard: &dyn crate::PinnedPrincipal,
        _request: Correction,
    ) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn removal(
        &self,
        _scope: &Scope,
        _guard: &dyn crate::PinnedPrincipal,
        _request: Removal,
    ) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn visibility(
        &self,
        scope: &Scope,
        guard: &dyn crate::PinnedPrincipal,
        request: Visibility,
    ) -> Result<Value>;
}

/// Requested bounds on an advisory walk from one memory.
pub struct Neighborhood {
    pub origin: String,
    pub depth: usize,
    pub nodes: usize,
}

/// Service-configured topology and Recall authority. The management service
/// keeps the authenticated scoped Viewer pinned through the entire read.
pub trait MemoryGraph {
    fn neighborhood(
        &self,
        scope: &Scope,
        guard: &dyn crate::PinnedPrincipal,
        request: Neighborhood,
    ) -> Result<Value>;
}
