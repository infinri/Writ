//! Local /manage/v1 knowledge and Recall operations. The launcher selects stores.
use std::{
    env, fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process::ExitCode,
};
use writ_kernel::json::{self, Value};
use writ_local_management::{knowledge::KnowledgeReader, recall::RecallLifecycle};
use writ_policy_management_lab::{
    error_response, identity::CatalogAuthority, memory::MemoryReader, preflight_v1, Error, Result,
    Scope, Service, Store, MAX_CREDENTIAL, MAX_REQUEST,
};

fn configured_path(name: &str) -> Result<PathBuf> {
    let path = PathBuf::from(env::var_os(name).ok_or(Error::Unavailable)?);
    if !path.is_absolute() {
        return Err(Error::Unavailable);
    }
    Ok(path)
}

fn input(reader: impl Read, limit: usize) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader
        .take(limit as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| Error::Unavailable)?;
    if bytes.len() > limit {
        return Err(Error::LimitExceeded);
    }
    Ok(bytes)
}

fn run() -> Result<Vec<u8>> {
    let arguments: Vec<_> = env::args_os().skip(1).take(4).collect();
    let [command, store, credential] = arguments.as_slice() else {
        return Err(Error::InvalidRequest);
    };
    if command != "memory" && command != "knowledge" {
        return Err(Error::InvalidRequest);
    }
    if !fs::symlink_metadata(credential).is_ok_and(|m| m.is_file()) {
        return Err(Error::Unauthorized);
    }
    let token = input(
        fs::File::open(credential).map_err(|_| Error::Unauthorized)?,
        MAX_CREDENTIAL,
    )?;
    let identity = CatalogAuthority(configured_path("WRIT_MANAGEMENT_IDENTITY_DB")?);
    let bytes = input(io::stdin().lock(), MAX_REQUEST)?;
    let request = match preflight_v1(&identity, &token, &bytes, false, false) {
        Ok(req) => req,
        Err(report) => return Ok(report),
    };
    if !(command == "knowledge" && request.reads_knowledge()
        || command == "memory" && request.reads_memory())
    {
        return Err(Error::InvalidRequest);
    }
    let store = Store::open_without_recovery(Path::new(store))?;
    let service = Service::new(&store, Some(&identity));
    let response = if command == "knowledge" {
        let reader = KnowledgeReader {
            directory: configured_path("WRIT_KNOWLEDGE_CATALOG")?,
            policy: configured_path("WRIT_KNOWLEDGE_POLICY")?,
        };
        service.with_knowledge(&reader).execute(&token, request)?
    } else {
        let setting = |name| env::var(name).map_err(|_| Error::Unavailable);
        let reader = MemoryReader {
            python: configured_path("WRIT_RECALL_PYTHON")?,
            modules: configured_path("WRIT_RECALL_MODULES")?,
            database: configured_path("WRIT_RECALL_DB")?,
            scope: Scope {
                tenant: setting("WRIT_RECALL_TENANT")?,
                project: setting("WRIT_RECALL_PROJECT")?,
            },
            generation: setting("WRIT_RECALL_GENERATION")?,
            max_state_bytes: setting("WRIT_RECALL_MAX_STATE_BYTES")?
                .parse()
                .map_err(|_| Error::Unavailable)?,
        };
        let evidence = if request.corrects_memory() {
            Some(
                evidence_catalog::PromotionCatalog::open(
                    &configured_path("WRIT_RECALL_EVIDENCE_CATALOG")?,
                    &configured_path("WRIT_RECALL_EVIDENCE_ADMISSION")?,
                )
                .map_err(|_| Error::Unavailable)?,
            )
        } else {
            None
        };
        let writer = RecallLifecycle {
            evidence,
            database: reader.database.clone(),
            scope: reader.scope.clone(),
            generation: reader.generation.clone(),
            max_state_bytes: reader.max_state_bytes,
        };
        service
            .with_memory(&reader)
            .with_memory_lifecycle(&writer)
            .execute(&token, request)?
    };
    Ok(response.encode())
}

fn main() -> ExitCode {
    let report = run().unwrap_or_else(error_response);
    let mut output = io::stdout().lock();
    if output
        .write_all(&report)
        .and_then(|_| output.write_all(b"\n"))
        .is_err()
    {
        return ExitCode::FAILURE;
    }
    if json::parse(&report)
        .ok()
        .and_then(|v| v.get("ok").and_then(Value::as_bool))
        == Some(true)
    {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
