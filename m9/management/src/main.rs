//! Local /manage/v1 knowledge and Recall operations. The launcher selects stores.
mod bootstrap_management;
mod otlp_metrics;
mod policy_inspection;
mod recovery_catalog;
mod source_graph;

use std::{
    env, fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process::ExitCode,
};
use writ_local_management::{
    graph::GraphReader, knowledge::KnowledgeReader, recall::RecallLifecycle, views,
};
use writ_policy_management_lab::{
    error_response, identity::CatalogAuthority, memory::MemoryReader, preflight_v1, Error,
    RequestV1, Result, Scope, Service, Store, MAX_CREDENTIAL, MAX_REQUEST,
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

fn regular_file(path: &Path) -> Result<fs::File> {
    use rustix::fs::{open, Mode, OFlags};

    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK;
    let file = fs::File::from(open(path, flags, Mode::empty()).map_err(|_| Error::Unauthorized)?);
    if !file.metadata().map_err(|_| Error::Unavailable)?.is_file() {
        return Err(Error::Unavailable);
    }
    Ok(file)
}

fn credential_file(path: &Path) -> Result<fs::File> {
    use std::os::unix::fs::MetadataExt;
    let file = regular_file(path).map_err(|_| Error::Unauthorized)?;
    let metadata = file.metadata().map_err(|_| Error::Unauthorized)?;
    if metadata.uid() != rustix::process::geteuid().as_raw() || metadata.mode() & 0o077 != 0 {
        return Err(Error::Unauthorized);
    }
    Ok(file)
}

fn output(service: Service<'_>, token: &[u8], request: RequestV1, html: bool) -> Result<Vec<u8>> {
    if html {
        return service
            .present_advisory(token, request, views::render)
            .map(String::into_bytes);
    }
    Ok(service.execute(token, request)?.encode())
}

fn registry_owner(
    family: &str,
    identity: &CatalogAuthority,
    token: &[u8],
    raw: &[u8],
    request: &RequestV1,
    html: bool,
) -> Result<(Vec<u8>, bool)> {
    use writ_policy_management_lab::{Authenticator, ResponseV1};
    let invoke = || {
        writ_local_management::administration_client::invoke(family, &identity.0, token, raw, false)
    };
    if !html {
        return invoke();
    }
    let (scope, operation) = request.advisory_view().ok_or(Error::InvalidRequest)?;
    let guard = identity.pin(token).ok_or(Error::Unauthorized)?;
    let (bytes, success) = invoke()?;
    if !success {
        return Ok((bytes, false));
    }
    let writ_kernel::json::Value::Obj(mut response) =
        writ_kernel::json::parse(&bytes).map_err(|_| Error::Unavailable)?
    else {
        return Err(Error::Unavailable);
    };
    let result = response.remove("result").ok_or(Error::Unavailable)?;
    let response = match family {
        "contracts" => ResponseV1::Contract(result),
        "packs" => ResponseV1::Pack(result),
        _ => return Err(Error::InvalidRequest),
    };
    let page = views::render(scope, operation, response)?;
    if !guard.still_valid() {
        return Err(Error::Unauthorized);
    }
    Ok((page.into_bytes(), true))
}

fn logging_owner() -> Result<writ_local_management::installation_logging::LoggingOwner> {
    Ok(writ_local_management::installation_logging::LoggingOwner {
        path: configured_path("WRIT_INSTALLATION_SETTINGS_DB")?,
        installation: env::var("WRIT_INSTALLATION_ID").map_err(|_| Error::Unavailable)?,
        generation: env::var("WRIT_INSTALLATION_SETTINGS_GENERATION")
            .map_err(|_| Error::Unavailable)?,
    })
}

fn audit_owner(store: &Store) -> Result<writ_policy_management_lab::audit::AuditReader> {
    use writ_policy_management_lab::audit::AuditReader;
    match (
        env::var_os("WRIT_MANAGEMENT_AUDIT_SOURCE"),
        env::var_os("WRIT_MANAGEMENT_AUDIT_DB"),
    ) {
        (Some(mode), None) if mode == "draft-owner" => Ok(AuditReader::draft_owner(store)),
        (None, Some(path)) if Path::new(&path).is_absolute() => {
            Ok(AuditReader::new(Path::new(&path)))
        }
        _ => Err(Error::Unavailable),
    }
}

fn recall_reader() -> Result<MemoryReader> {
    let setting = |key| env::var(key).map_err(|_| Error::Unavailable);
    Ok(MemoryReader {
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
    })
}

fn run() -> Result<(Vec<u8>, bool)> {
    let arguments: Vec<_> = env::args_os().skip(1).take(5).collect();
    if let [command, catalog, credential, mode] = arguments.as_slice() {
        if command == "bootstrap-admin" {
            if mode != "--preview" && mode != "--apply" {
                return Err(Error::InvalidRequest);
            }
            let token = input(credential_file(Path::new(credential))?, MAX_CREDENTIAL)?;
            let body = input(io::stdin().lock(), 4096)?;
            return bootstrap_management::run(Path::new(catalog), &token, &body, mode == "--apply")
                .map(|bytes| (bytes, true));
        }
    }
    if arguments.len() == 1 && arguments[0] == "help" {
        return Ok((views::error_help_page().into_bytes(), true));
    }
    if let [command, pin] = arguments.as_slice() {
        if command == "verify-audit" {
            let raw = input(io::stdin().lock(), MAX_REQUEST)?;
            let archive = writ_kernel::json::parse(&raw).map_err(|_| Error::InvalidRequest)?;
            let result = writ_policy_management_lab::audit_export::verify(
                &archive,
                pin.to_str().ok_or(Error::InvalidRequest)?,
                None,
            )?;
            return Ok((result.to_json_text().into_bytes(), true));
        }
    }
    if let [command, purge] = arguments.as_slice() {
        if command == "verify-recovery-catalog" {
            recovery_catalog::verify(Path::new(purge))?;
            return Ok((b"verified private catalog".to_vec(), true));
        }
        if command == "reconcile-source-graph" {
            return source_graph::run(purge.to_str().ok_or(Error::InvalidRequest)?)
                .map(|bytes| (bytes, true));
        }
    }
    let (command, store, credential, html, open_page) = match arguments.as_slice() {
        [cmd, db, token] => (cmd, db, token, false, false),
        [cmd, db, token, format] if cmd == "operations" && format == "--otlp" => {
            (cmd, db, token, false, false)
        }
        [cmd, db, token, format] if format == "--html" => (cmd, db, token, true, false),
        [cmd, db, token, flag] if cmd == "approvals" && flag == "--open" => {
            (cmd, db, token, false, true)
        }
        _ => return Err(Error::InvalidRequest),
    };
    if command != "keys"
        && command != "integrations"
        && command != "administration"
        && command != "approvals"
        && command != "identity"
        && command != "packs"
        && command != "contracts"
        && command != "operations"
        && command != "search"
        && command != "evaluators"
        && command != "waivers"
        && command != "policy"
        && command != "settings"
        && command != "memory"
        && command != "knowledge"
        && command != "audit"
        && command != "curate"
    {
        return Err(Error::InvalidRequest);
    }
    let token = input(credential_file(Path::new(credential))?, MAX_CREDENTIAL)?;
    if let Some(expected) = env::var_os("WRIT_BROWSER_CREDENTIAL_DIGEST") {
        if expected.to_str() != Some(writ_kernel::json::Digest::of_bytes(&token).as_str()) {
            return Err(Error::Unauthorized);
        }
    }
    let identity = CatalogAuthority(configured_path("WRIT_MANAGEMENT_IDENTITY_DB")?);
    let bytes = input(io::stdin().lock(), MAX_REQUEST)?;
    if let Some(family @ ("administration" | "integrations" | "keys")) = command.to_str() {
        return writ_local_management::administration_client::invoke(
            family,
            &identity.0,
            &token,
            &bytes,
            html,
        );
    }
    let request = match preflight_v1(&identity, &token, &bytes, false, false) {
        Ok(req) => req,
        Err(report) => return Ok((report, false)),
    };
    if command == "contracts"
        && request.manages_contracts()
        && env::var_os("WRIT_CONTRACT_OWNER_SOCKET").is_some()
    {
        return registry_owner("contracts", &identity, &token, &bytes, &request, html);
    }
    if command == "packs"
        && request.manages_packs()
        && env::var_os("WRIT_PACK_OWNER_SOCKET").is_some()
    {
        return registry_owner("packs", &identity, &token, &bytes, &request, html);
    }
    if command == "policy"
        && request.uses_publication_owner()
        && (request.publication_inspection_scope().is_none()
            || env::var_os("WRIT_POLICY_OWNER_SOCKET").is_some())
    {
        if html {
            return Err(Error::InvalidRequest);
        }
        return writ_local_management::administration_client::invoke(
            "policy",
            &identity.0,
            &token,
            &bytes,
            false,
        );
    }
    if command == "evaluators" {
        use writ_policy_management_lab::EvaluatorOperation::{Inspect, Recover};
        let op = request.evaluator_operation().ok_or(Error::InvalidRequest)?;
        if html {
            return Err(Error::InvalidRequest);
        }
        if !matches!(op, Inspect | Recover) || env::var_os("WRIT_EVALUATOR_OWNER_SOCKET").is_some()
        {
            return writ_local_management::administration_client::invoke(
                "evaluators",
                &identity.0,
                &token,
                &bytes,
                false,
            );
        }
    }
    if command == "waivers" {
        let op = request.waiver_operation().ok_or(Error::InvalidRequest)?;
        if html {
            return Err(Error::InvalidRequest);
        }
        if op != writ_policy_management_lab::WaiverOperation::Inspect
            || env::var_os("WRIT_WAIVER_OWNER_SOCKET").is_some()
        {
            return writ_local_management::administration_client::invoke(
                "waivers",
                &identity.0,
                &token,
                &bytes,
                false,
            );
        }
    }
    if !(command == "evaluators"
        || command == "waivers"
        || command == "approvals"
            && request
                .advisory_view()
                .is_some_and(|(_, op)| op == "approval.channel")
        || command == "identity" && request.reads_credential_metadata()
        || command == "packs"
            && request
                .advisory_view()
                .is_some_and(|(_, op)| matches!(op, "packs.inspect" | "packs.history"))
        || command == "contracts" && request.manages_contracts()
        || command == "operations"
            && request.advisory_view().is_some_and(|(_, op)| {
                matches!(
                    op,
                    "control.health"
                        | "control.metrics"
                        | "control.posture"
                        | "control.warnings"
                        | "control.diagnostics"
                        | "integration.coverage"
                )
            })
        || command == "search"
            && request
                .advisory_view()
                .is_some_and(|(_, op)| op == "control.search")
        || command == "policy"
            && (request.manages_local_drafts() || request.publication_inspection_scope().is_some())
        || command == "settings" && request.manages_installation_logging()
        || command == "knowledge" && request.reads_knowledge()
        || command == "curate"
            && (request.manages_source_metadata()
                || request.manages_import()
                || request.manages_knowledge_health()
                || request.manages_knowledge_lifecycle())
        || command == "audit" && (request.reads_audit_events() || request.reads_grant_history())
        || command == "memory" && request.reads_memory())
    {
        return Err(Error::InvalidRequest);
    }
    if html && request.advisory_view().is_none() {
        return Err(Error::InvalidRequest);
    }
    let store = if request.commits_draft() {
        Store::open(Path::new(store))?
    } else {
        Store::open_without_recovery(Path::new(store))?
    };
    let service = Service::new(&store, Some(&identity));
    let observer = || {
        Ok::<_, Error>(writ_local_management::operations::Observer {
            path: configured_path("WRIT_OPERATIONS_DB")?,
            identity: env::var("WRIT_OPERATIONS_OWNER").map_err(|_| Error::Unavailable)?,
            generation: env::var("WRIT_OPERATIONS_GENERATION").map_err(|_| Error::Unavailable)?,
        })
    };
    let response = if command == "evaluators" {
        let owner = writ_policy_management_lab::managed_evaluator::ServiceEvaluatorInspection {
            path: configured_path("WRIT_EVALUATOR_LEDGER")?,
            ledger_id: env::var("WRIT_EVALUATOR_LEDGER_ID")
                .ok()
                .and_then(|id| writ_ledger_sqlite::LedgerId::parse(&id))
                .ok_or(Error::Unavailable)?,
        };
        output(service.with_evaluator(&owner), &token, request, false)?
    } else if command == "waivers" {
        let owner = writ_policy_management_lab::managed_waiver::GovernedWaiverInspection {
            path: configured_path("WRIT_WAIVER_LEDGER")?,
            ledger_id: env::var("WRIT_WAIVER_LEDGER_ID")
                .ok()
                .and_then(|id| writ_ledger_sqlite::LedgerId::parse(&id))
                .ok_or(Error::Unavailable)?,
        };
        output(service.with_waiver(&owner), &token, request, false)?
    } else if let Some(scope) = request.publication_inspection_scope() {
        let registry = policy_inspection::open(scope)?;
        let mut service = service.with_publication(&registry);
        let captures;
        if request.compares_recorded() {
            captures = writ_policy_management_lab::comparison::RecordedTransitions::open(
                &configured_path("WRIT_MANAGEMENT_TRANSITIONS")?,
            )?;
            service = service.with_recorded_transitions(&captures);
        }
        output(service, &token, request, html)?
    } else if command == "approvals" {
        let owner = writ_local_management::approval_channel::LocalApproval {
            observer: observer()?,
            config: configured_path("WRIT_APPROVAL_SERVICE_CONFIG")?,
            digest: env::var("WRIT_APPROVAL_SERVICE_DIGEST").map_err(|_| Error::Unavailable)?,
        };
        output(service.with_approval_channel(&owner), &token, request, html)?
    } else if command == "operations" {
        let owner = observer()?;
        if arguments.get(3).is_some_and(|flag| flag == "--otlp") {
            let (scope, op) = request.advisory_view().ok_or(Error::InvalidRequest)?;
            if op != "control.metrics" {
                return Err(Error::InvalidRequest);
            }
            let scope = scope.clone();
            let bytes = output(service.with_operations(&owner), &token, request, false)?;
            otlp_metrics::encode(&bytes, &scope)?
        } else {
            output(service.with_operations(&owner), &token, request, html)?
        }
    } else if command == "search" {
        let audit = audit_owner(&store).ok();
        let memory = recall_reader().ok();
        let knowledge = configured_path("WRIT_KNOWLEDGE_CATALOG")
            .and_then(|directory| {
                Ok(KnowledgeReader {
                    directory,
                    policy: configured_path("WRIT_KNOWLEDGE_POLICY")?,
                })
            })
            .ok();
        let inventory = observer().ok();
        let mut service = service;
        if let Some(inventory) = inventory.as_ref() {
            service = service.with_operations(inventory);
        }
        if let Some(audit) = audit.as_ref() {
            service = service.with_audit(audit);
        }
        if let Some(memory) = memory.as_ref() {
            service = service.with_memory(memory);
        }
        if let Some(knowledge) = knowledge.as_ref() {
            service = service.with_knowledge(knowledge);
        }
        output(service, &token, request, html)?
    } else if command == "packs" {
        let path = configured_path("WRIT_PACK_REGISTRY_DB")?;
        let identity = env::var("WRIT_PACK_REGISTRY_ID").map_err(|_| Error::Unavailable)?;
        let owner = writ_policy_management_lab::pack_registry::PackRegistryReader {
            path: &path,
            identity: &identity,
        };
        output(service.with_packs(&owner), &token, request, html)?
    } else if command == "contracts" {
        let owner = writ_local_management::local_contracts::LocalContracts;
        output(service.with_contracts(&owner), &token, request, html)?
    } else if command == "policy" || command == "identity" {
        output(service, &token, request, html)?
    } else if command == "settings" {
        let owner = logging_owner()?;
        output(
            service.with_installation_logging(&owner),
            &token,
            request,
            html,
        )?
    } else if command == "audit" && request.reads_audit_events() {
        let reader = audit_owner(&store)?;
        let capture = if request
            .advisory_view()
            .is_some_and(|(_, op)| matches!(op, "audit.transition" | "audit.transition_attempt"))
            && env::var_os("WRIT_MANAGEMENT_TRANSITIONS").is_some()
        {
            Some(
                writ_policy_management_lab::comparison::RecordedTransitions::open(
                    &configured_path("WRIT_MANAGEMENT_TRANSITIONS")?,
                )?,
            )
        } else {
            None
        };
        let mut service = service.with_audit(&reader);
        if let Some(capture) = capture.as_ref() {
            service = service.with_recorded_transitions(capture);
        }
        output(service, &token, request, html)?
    } else if command == "audit" {
        output(service, &token, request, html)?
    } else if command == "curate" && request.manages_knowledge_lifecycle() {
        let impact_graph = if request.reads_source_deletion_impact() {
            let setting = |k| env::var(k).map_err(|_| Error::Unavailable);
            let scope = writ_neo4j::Scope {
                tenant: setting("WRIT_RECALL_TENANT")?,
                project: setting("WRIT_RECALL_PROJECT")?,
            };
            let db = writ_neo4j::SqliteAuthority::new(
                &configured_path("WRIT_RECALL_DB")?,
                scope.clone(),
                setting("WRIT_RECALL_GENERATION")?,
                setting("WRIT_RECALL_MAX_STATE_BYTES")?
                    .parse()
                    .map_err(|_| Error::Unavailable)?,
            )
            .map_err(|_| Error::Unavailable)?;
            let password = String::from_utf8(input(
                credential_file(&configured_path("WRIT_RECALL_NEO4J_PASSWORD_FILE")?)?,
                4096,
            )?)
            .map_err(|_| Error::Unavailable)?;
            let query = GraphReader::tls(
                &setting("WRIT_RECALL_NEO4J_AUTHORITY")?,
                input(
                    regular_file(&configured_path("WRIT_RECALL_NEO4J_ROOT_DER")?)?,
                    65536,
                )?,
                &setting("WRIT_RECALL_NEO4J_USER")?,
                &password,
            )?;
            let graph = writ_neo4j::Neo4jGraphPort::new(
                query,
                writ_neo4j::Limits {
                    nodes: 100_000,
                    edges: 100_000,
                },
            )
            .map_err(|_| Error::Unavailable)?;
            Some(writ_local_management::source_lifecycle::ImpactGraph { scope, db, graph })
        } else {
            None
        };
        let owner = writ_local_management::source_lifecycle::LifecycleOwner {
            source_time: writ_local_management::source_lifecycle::local_time,
            impact_graph,
            policy: configured_path("WRIT_KNOWLEDGE_POLICY")?,
            catalog: env::var_os("WRIT_KNOWLEDGE_CATALOG").map(PathBuf::from),
            stages: env::var_os("WRIT_KNOWLEDGE_STAGES").map(PathBuf::from),
        };
        output(
            service.with_knowledge_lifecycle(&owner),
            &token,
            request,
            html,
        )?
    } else if command == "curate" && request.manages_knowledge_health() {
        let owner = writ_local_management::health::HealthOwner {
            policy: configured_path("WRIT_KNOWLEDGE_POLICY")?,
            catalog: env::var_os("WRIT_KNOWLEDGE_CATALOG").map(PathBuf::from),
        };
        output(service.with_knowledge_health(&owner), &token, request, html)?
    } else if command == "curate" && request.manages_import() {
        let owner = writ_local_management::imports::ImportOwner {
            policy: configured_path("WRIT_KNOWLEDGE_POLICY")?,
            current_catalog: env::var_os("WRIT_KNOWLEDGE_CATALOG").map(PathBuf::from),
            stages: configured_path("WRIT_KNOWLEDGE_STAGES")?,
        };
        output(service.with_imports(&owner), &token, request, html)?
    } else if command == "curate" {
        let owner = writ_local_management::source_metadata::MetadataOwner(configured_path(
            "WRIT_KNOWLEDGE_POLICY",
        )?);
        output(service.with_source_metadata(&owner), &token, request, html)?
    } else if command == "knowledge" {
        let reader = KnowledgeReader {
            directory: configured_path("WRIT_KNOWLEDGE_CATALOG")?,
            policy: configured_path("WRIT_KNOWLEDGE_POLICY")?,
        };
        output(service.with_knowledge(&reader), &token, request, html)?
    } else {
        let setting = |name| env::var(name).map_err(|_| Error::Unavailable);
        let database = configured_path("WRIT_RECALL_DB")?;
        let scope = Scope {
            tenant: setting("WRIT_RECALL_TENANT")?,
            project: setting("WRIT_RECALL_PROJECT")?,
        };
        let generation = setting("WRIT_RECALL_GENERATION")?;
        let max_state_bytes = setting("WRIT_RECALL_MAX_STATE_BYTES")?
            .parse()
            .map_err(|_| Error::Unavailable)?;
        if request.reads_memory_graph() {
            let secret = credential_file(&configured_path("WRIT_RECALL_NEO4J_PASSWORD_FILE")?)
                .map_err(|_| Error::Unavailable)?;
            let password =
                String::from_utf8(input(secret, 4096)?).map_err(|_| Error::Unavailable)?;
            let ca = regular_file(&configured_path("WRIT_RECALL_NEO4J_ROOT_DER")?)
                .map_err(|_| Error::Unavailable)?;
            let query = GraphReader::tls(
                &setting("WRIT_RECALL_NEO4J_AUTHORITY")?,
                input(ca, 65536)?,
                &setting("WRIT_RECALL_NEO4J_USER")?,
                &password,
            )?;
            let graph = GraphReader::new(query, &database, &scope, generation, max_state_bytes)?;
            output(service.with_memory_graph(&graph), &token, request, html)?
        } else {
            let reader = MemoryReader {
                python: configured_path("WRIT_RECALL_PYTHON")?,
                modules: configured_path("WRIT_RECALL_MODULES")?,
                database,
                scope,
                generation,
                max_state_bytes,
            };
            let evidence = if request.requires_memory_evidence() {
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
            let session_note_limit = env::var_os("WRIT_RECALL_SESSION_NOTE_LIMIT_SECONDS")
                .map(|value| {
                    value
                        .to_str()
                        .ok_or(Error::Unavailable)?
                        .parse()
                        .map_err(|_| Error::Unavailable)
                })
                .transpose()?;
            let writer = RecallLifecycle {
                evidence,
                session_note_limit,
                database: reader.database.clone(),
                scope: reader.scope.clone(),
                generation: reader.generation.clone(),
                max_state_bytes: reader.max_state_bytes,
            };
            output(
                service.with_memory(&reader).with_memory_lifecycle(&writer),
                &token,
                request,
                html,
            )?
        }
    };
    if open_page {
        let data = writ_kernel::json::parse(&response).map_err(|_| Error::Unavailable)?;
        let port = data
            .get("result")
            .and_then(|v| v.get("port"))
            .and_then(writ_kernel::json::Value::as_int)
            .and_then(|n| u16::try_from(n).ok())
            .filter(|p| *p > 0)
            .ok_or(Error::Unavailable)?;
        let opener = if cfg!(target_os = "macos") {
            "/usr/bin/open"
        } else {
            "/usr/bin/xdg-open"
        };
        let status = std::process::Command::new(opener)
            .arg(format!("http://localhost:{port}/"))
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .status()
            .map_err(|_| Error::Unavailable)?;
        if !status.success() {
            return Err(Error::Unavailable);
        }
    }
    Ok((response, true))
}

fn main() -> ExitCode {
    let (report, ok) = run().unwrap_or_else(|error| (error_response(error), false));
    let component = match env::args_os().nth(1).as_deref().and_then(|s| s.to_str()) {
        Some("settings") => Some("settings"),
        Some("memory") => Some("recall"),
        Some("knowledge" | "curate") => Some("knowledge"),
        Some("audit" | "identity") => Some("access-review"),
        _ => None,
    };
    if let (Some(component), Ok(owner)) = (component, logging_owner()) {
        // Operational telemetry never changes the committed outcome; mutation owners enforce their own audit.
        let _ = owner.emit(component, ok, &mut io::stderr().lock());
    }
    let report = if !ok && env::args_os().nth(4).as_deref() == Some(std::ffi::OsStr::new("--html"))
    {
        views::error_page(&report).into_bytes()
    } else {
        report
    };
    let mut output = io::stdout().lock();
    if output
        .write_all(&report)
        .and_then(|_| {
            if report.ends_with(b"\n") {
                Ok(())
            } else {
                output.write_all(b"\n")
            }
        })
        .is_err()
    {
        return ExitCode::FAILURE;
    }
    if ok {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
