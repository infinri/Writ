//! Explicitly disposable package runner with the existing D-059 fixture
//! authorities and a launcher-selected M7 source. No deployment credentials.
use std::{
    io::{self, Read, Write},
    path::Path,
    process::ExitCode,
};
use writ_kernel::json::{self, Value};
use writ_policy_management_lab::{
    contract_fixture, error_response, evaluator_fixture, fixture, knowledge::KnowledgeBoundary,
    pack_fixture::FixturePackAuthority, pack_registry::PackRegistry, preflight_v1, Error, Result,
    Scope, Service, Store, MAX_CREDENTIAL, MAX_REQUEST,
};

fn bounded(input: impl Read, max: usize) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    input
        .take(max as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| Error::Unavailable)?;
    if bytes.len() > max {
        return Err(Error::LimitExceeded);
    }
    Ok(bytes)
}

fn run() -> Result<Vec<u8>> {
    let args: Vec<_> = std::env::args_os().skip(1).take(6).collect();
    let [management, credential, registry, evaluator, source] = args.as_slice() else {
        return Err(Error::InvalidRequest);
    };
    let token = bounded(
        std::fs::File::open(credential).map_err(|_| Error::Unauthorized)?,
        MAX_CREDENTIAL,
    )?;
    let authority = fixture::authority();
    let request = match preflight_v1(
        &authority,
        &token,
        &bounded(io::stdin().lock(), MAX_REQUEST)?,
        false,
        false,
    ) {
        Ok(request) => request,
        Err(response) => return Ok(response),
    };
    if !request.manages_packs() {
        return Err(Error::InvalidRequest);
    }
    let store = Store::open_without_recovery(Path::new(management))?;
    let contracts = contract_fixture::open(Path::new(registry))?;
    let publisher = FixturePackAuthority::default();
    let reader = SampleSource(Path::new(source));
    let registry = PackRegistry::new(
        &contracts,
        Path::new(evaluator),
        evaluator_fixture::pack_dependencies(),
        &publisher,
    )
    .with_knowledge(&reader);
    Ok(Service::new(&store, Some(&authority))
        .with_packs(&registry)
        .execute(&token, request)?
        .encode())
}

fn main() -> ExitCode {
    let response = run().unwrap_or_else(error_response);
    let ok = json::parse(&response)
        .ok()
        .and_then(|v| v.get("ok").and_then(Value::as_bool))
        .unwrap_or(false);
    if io::stdout().lock().write_all(&response).is_ok() && ok {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

/// Disposable CLI input selected by the developer, outside package data.
struct SampleSource<'a>(&'a Path);

impl KnowledgeBoundary for SampleSource<'_> {
    fn read(&self, scope: &Scope, query: &str, inspect: bool) -> Result<Value> {
        use evidence_catalog::{Catalog, Observation};
        if scope != &contract_fixture::scope() || inspect {
            return Err(Error::NotFound);
        }
        let file = std::fs::File::open(self.0).map_err(|_| Error::Unavailable)?;
        if !file.metadata().map_err(|_| Error::Unavailable)?.is_file() {
            return Err(Error::InvalidRequest);
        }
        let document = bounded(file, 16384)?;
        std::str::from_utf8(&document).map_err(|_| Error::InvalidRequest)?;
        let scope = evidence_catalog::Scope {
            tenant: &scope.tenant,
            project: &scope.project,
        };
        let mut catalog = Catalog::new(16384);
        let id = catalog
            .record(
                scope,
                document,
                Observation {
                    source_ref: "developer-sample".into(),
                    observed_at_unix_secs: 0,
                },
            )
            .map_err(|_| Error::InvalidRequest)?;
        catalog
            .refresh_generation(scope, None, &[id.as_str()])
            .map_err(|_| Error::Unavailable)?;
        let hits = catalog
            .retrieve(scope, query, 1, 16384)
            .map_err(|_| Error::InvalidRequest)?;
        Ok(json::obj([(
            "matches",
            Value::Arr(
                hits.iter()
                    .map(|hit| json::obj([("digest", json::s(hit.evidence.digest().as_str()))]))
                    .collect(),
            ),
        )]))
    }
}
