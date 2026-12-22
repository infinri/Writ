//! Bounded advisory workflow. The pack owner holds the selection and evaluator
//! fences while resolving knowledge and committing a content-free receipt.
use super::*;
use std::time::{Duration, Instant};

const RUN_SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS pack_runs(
    subject TEXT NOT NULL, run_id TEXT NOT NULL, request_digest TEXT NOT NULL,
    receipt TEXT NOT NULL, receipt_digest TEXT NOT NULL,
    PRIMARY KEY(subject, run_id)
) STRICT, WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS pack_runs_no_update BEFORE UPDATE ON pack_runs
BEGIN SELECT RAISE(ABORT,'immutable run'); END;
CREATE TRIGGER IF NOT EXISTS pack_runs_no_delete BEFORE DELETE ON pack_runs
BEGIN SELECT RAISE(ABORT,'immutable run'); END;";

impl PackRegistry<'_> {
    pub(super) fn workflow(
        &self,
        caller: &Caller<'_>,
        op: PackOperation,
        mut fields: Map,
    ) -> Result<Value> {
        let request = digest(&Value::Obj(fields.clone()))?;
        let target = Target::parse(&mut fields)?;
        let run_id = take_string(&mut fields, "run_id")?;
        if !valid_label(&run_id) {
            return Err(Error::InvalidRequest);
        }
        if op == PackOperation::Result {
            finish(&fields)?;
            let db = self.contracts.pack_connection(false)?;
            let exists: bool = db.query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='pack_runs')",
                [],
                |row| row.get(0),
            ).map_err(unavailable)?;
            if !exists {
                return Err(Error::NotFound);
            }
            let (_, receipt) = recorded(&db, caller.subject, &run_id)?.ok_or(Error::NotFound)?;
            if receipt.get("pack_id") != Some(&json::s(&target.id))
                || receipt.get("pack_version") != Some(&json::s(&target.version))
            {
                return Err(Error::NotFound);
            }
            (caller.reauthorize)()?;
            return Ok(receipt);
        }
        let workflow = take_string(&mut fields, "workflow_id")?;
        let query = take_string(&mut fields, "query")?;
        finish(&fields)?;
        if !valid_label(&workflow) || query.trim().is_empty() || query.len() > 256 {
            return Err(Error::InvalidRequest);
        }
        let start = Instant::now();
        self.with_evaluator(true, |snapshot| {
            let mut db = self.contracts.pack_connection(true)?;
            let tx = db
                .transaction_with_behavior(TransactionBehavior::Immediate)
                .map_err(unavailable)?;
            // Additive, transactional initialization also upgrades existing D-059 owners.
            tx.execute_batch(RUN_SCHEMA).map_err(unavailable)?;
            if let Some((prior, receipt)) = recorded(&tx, caller.subject, &run_id)? {
                if prior != request.as_str() {
                    return Err(Error::RevisionConflict);
                }
                (caller.reauthorize)()?;
                return Ok(receipt);
            }
            if active(&tx, &target.id)?.as_deref() != Some(&target.version) {
                return Err(Error::NotFound);
            }
            let env = Envelope::parse(
                stored(&tx, &target.id, &target.version)?,
                caller.scope,
                &target.id,
                &target.version,
            )?;
            let publisher = self.verify(&tx, snapshot, caller.scope, &target, &env)?;
            let manifest = &env.manifest;
            let declared = crate::packs::items(manifest, "workflows")?
                .iter()
                .find(|item| item.get("workflow_id").and_then(Value::as_str) == Some(&workflow))
                .ok_or(Error::NotFound)?;
            if !crate::packs::retrieval_workflow(manifest, declared)? {
                return Err(Error::Unsupported);
            }
            let seconds = manifest
                .get("limits")
                .and_then(|v| v.get("max_duration_seconds"))
                .and_then(Value::as_int)
                .ok_or(Error::InvalidPack)?;
            let count: i64 = tx
                .query_row("SELECT count(*) FROM pack_runs", [], |r| r.get(0))
                .map_err(unavailable)?;
            if count >= 8192 {
                return Err(Error::LimitExceeded);
            }
            (caller.reauthorize)()?;
            let result =
                self.knowledge
                    .ok_or(Error::Unavailable)?
                    .read(caller.scope, &query, false)?;
            let matches = crate::packs::items(&result, "matches")?
                .iter()
                .map(|hit| {
                    hit.get("digest")
                        .and_then(Value::as_str)
                        .filter(|d| ids::is_digest(d))
                        .map(json::s)
                        .ok_or(Error::Unavailable)
                })
                .collect::<Result<Vec<_>>>()?;
            let artifact = json::obj([("matches", Value::Arr(matches))]);
            let contract = env.contracts.first().ok_or(Error::InvalidPack)?;
            self.contracts
                .validate_pack_artifact(&tx, contract, &artifact)?;
            let receipt = json::obj([
                ("kind", json::s("writ-pack-run/1")),
                ("run_id", json::s(&run_id)),
                ("scope", scope_value(caller.scope)),
                ("subject", json::s(caller.subject)),
                ("pack_id", json::s(&target.id)),
                ("pack_version", json::s(&target.version)),
                ("at", json::s(&self.authority.now()?.to_string())),
                ("registry_identity", json::s(&registry_identity(&tx)?)),
                (
                    "task_type",
                    declared.get("task_type").ok_or(Error::InvalidPack)?.clone(),
                ),
                ("workflow_id", json::s(&workflow)),
                ("registry_revision", Value::Int(revision(&tx)?)),
                ("envelope_digest", json::s(digest(&env.value)?.as_str())),
                ("request_digest", json::s(request.as_str())),
                ("knowledge_digest", json::s(digest(&result)?.as_str())),
                ("artifact", artifact),
            ]);
            tx.execute(
                "INSERT INTO pack_runs VALUES (?1,?2,?3,?4,?5)",
                params![
                    caller.subject,
                    run_id,
                    request.as_str(),
                    json::canonical(&receipt).map_err(unavailable)?,
                    digest(&receipt)?.as_str()
                ],
            )
            .map_err(unavailable)?;
            (caller.reauthorize)()?;
            if !publisher.still_valid() {
                return Err(Error::Unauthorized);
            }
            if start.elapsed() >= Duration::from_secs(seconds.try_into().map_err(unavailable)?) {
                return Err(Error::LimitExceeded);
            }
            tx.commit().map_err(unavailable)?;
            Ok(receipt)
        })
    }
}

fn recorded(db: &Connection, subject: &str, run_id: &str) -> Result<Option<(String, Value)>> {
    let row: Option<(String, String, String)> = db
        .query_row(
            "SELECT request_digest, receipt, receipt_digest FROM pack_runs
         WHERE subject = ?1 AND run_id = ?2",
            [subject, run_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .optional()
        .map_err(unavailable)?;
    row.map(|(request, body, hash)| Ok((request, read_document(&body, &hash)?)))
        .transpose()
}
