//! Owner-side job runner for an already committed knowledge purge.
use super::{configured_path, credential_file, input, regular_file};
use std::{
    env, io,
    process::Command,
    time::{SystemTime, UNIX_EPOCH},
};
use writ_kernel::json::{self, Map, Value};
use writ_local_management::graph::GraphReader;
use writ_neo4j::{Binding, Checkpoint, Limits, Neo4jGraphPort, Scope, SqliteAuthority};
use writ_policy_management_lab::{Error, Result, MAX_REQUEST};

fn number(job: &mut Map, key: &str) -> Result<i64> {
    job.remove(key)
        .and_then(|v| v.as_int())
        .filter(|v| *v >= 0)
        .ok_or(Error::InvalidRequest)
}

fn setting(key: &str) -> Result<String> {
    env::var(key).map_err(|_| Error::Unavailable)
}

pub fn run(purge: &str) -> Result<Vec<u8>> {
    if purge.is_empty() || purge.len() > 256 || purge.chars().any(char::is_control) {
        return Err(Error::InvalidRequest);
    }
    let database = configured_path("WRIT_RECALL_DB")?;
    let scope = Scope {
        tenant: setting("WRIT_RECALL_TENANT")?,
        project: setting("WRIT_RECALL_PROJECT")?,
    };
    let store_id = setting("WRIT_RECALL_GENERATION")?;
    let max_bytes: usize = setting("WRIT_RECALL_MAX_STATE_BYTES")?
        .parse()
        .map_err(|_| Error::Unavailable)?;
    let store = SqliteAuthority::new(&database, scope.clone(), store_id.clone(), max_bytes)
        .map_err(|_| Error::Unavailable)?;
    let Value::Obj(mut job) =
        json::parse(&input(io::stdin().lock(), MAX_REQUEST)?).map_err(|_| Error::InvalidRequest)?
    else {
        return Err(Error::InvalidRequest);
    };
    let expected = number(&mut job, "expected_revision")?;
    let at = number(&mut job, "observed_at")?;
    let revision = number(&mut job, "previous_revision")?;
    let previous_at = number(&mut job, "previous_observed_at")?;
    let Some(Value::Str(digest)) = job.remove("previous_digest") else {
        return Err(Error::InvalidRequest);
    };
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| Error::Unavailable)?
        .as_secs();
    if !job.is_empty()
        || digest.len() != 64
        || !digest
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || at < previous_at
        || at as u64 > now
        || expected < revision
    {
        return Err(Error::InvalidRequest);
    }
    let previous = Checkpoint {
        binding: Binding {
            scope: scope.clone(),
            store_id: store_id.clone(),
            revision,
        },
        observed_at: previous_at,
        digest,
    };
    let secret = credential_file(&configured_path("WRIT_RECONCILIATION_NEO4J_PASSWORD_FILE")?)?;
    let password = String::from_utf8(input(secret, 4096)?).map_err(|_| Error::Unavailable)?;
    let ca = regular_file(&configured_path("WRIT_RECONCILIATION_NEO4J_ROOT_DER")?)?;
    let query = GraphReader::tls(
        &setting("WRIT_RECONCILIATION_NEO4J_AUTHORITY")?,
        input(ca, 65536)?,
        &setting("WRIT_RECONCILIATION_NEO4J_USER")?,
        &password,
    )?;
    let graph = Neo4jGraphPort::new(
        query,
        Limits {
            nodes: 100_000,
            edges: 100_000,
        },
    )
    .map_err(|_| Error::Unavailable)?;

    // The configured source/Recall worker reads the committed scoped purge,
    // computes the cited revisions and edge fences, and replays its exact receipt.
    const WORKER: &str = concat!(
        "import os, runpy, sys\n",
        "os.closerange(3, 2147483647)\n",
        "sys.path.insert(0, sys.argv.pop(1))\n",
        "runpy.run_module('reconcile_source', run_name='__main__')",
    );
    let child = Command::new(configured_path("WRIT_RECALL_PYTHON")?)
        .env_clear()
        .args(["-I", "-S", "-B", "-c", WORKER])
        .arg(configured_path("WRIT_RECALL_MODULES")?)
        .arg(configured_path("WRIT_KNOWLEDGE_POLICY")?)
        .arg(&database)
        .args([&scope.tenant, &scope.project, &store_id])
        .arg(max_bytes.to_string())
        .args([purge, "--graph-job"])
        .output()
        .map_err(|_| Error::Unavailable)?;
    if !child.status.success() || child.stdout.len() > 4096 {
        return Err(Error::Unavailable);
    }
    let receipt = json::parse(&child.stdout).map_err(|_| Error::Unavailable)?;
    let field = |name| {
        receipt
            .get(name)
            .and_then(Value::as_str)
            .ok_or(Error::Unavailable)
    };
    if receipt
        .get("purge_committed_at")
        .and_then(Value::as_int)
        .is_none_or(|time| time > at)
    {
        return Err(Error::RevisionConflict);
    }
    let operation = field("operation_id")?;
    let stored = store
        .read_operation_receipt(operation)
        .map_err(|_| Error::Unavailable)?
        .ok_or(Error::Unavailable)?;
    if !operation.starts_with("source-graph-")
        || stored.fingerprint != field("fingerprint")?
        || stored.binding.revision > expected
    {
        return Err(Error::RevisionConflict);
    }
    let binding = Binding {
        scope: scope.clone(),
        store_id,
        revision: expected,
    };
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|_| Error::Unavailable)?;
    let committed = runtime.block_on(async {
        let current = graph
            .publish_authority_revision(&store, &binding, at, Some(&previous))
            .await
            .map_err(|_| Error::RevisionConflict)?;
        graph
            .verify_restore_candidate(&current)
            .await
            .map_err(|_| Error::Unavailable)?;
        Ok(current)
    })?;
    if store
        .restore_checkpoint()
        .map_err(|_| Error::Unavailable)?
        .binding
        != binding
    {
        return Err(Error::RevisionConflict);
    }
    Ok(json::obj([
        ("purge_id", json::s(purge)),
        ("tenant", json::s(&scope.tenant)),
        ("project", json::s(&scope.project)),
        ("recall_operation", json::s(operation)),
        ("recall_fingerprint", json::s(&stored.fingerprint)),
        ("generation", json::s(&binding.store_id)),
        ("revision", Value::Int(binding.revision)),
        ("observed_at", Value::Int(committed.observed_at)),
        ("graph_digest", json::s(&committed.digest)),
    ])
    .to_json_text()
    .into_bytes())
}
