//! Verify retained original AuditEvent bytes and explicit decision evidence in
//! the scoped journal certified by a separately admitted archive custodian.
use super::*;
use source_deletion::Authority;
use std::collections::BTreeSet;
use writ_kernel::time::Timestamp;

fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v.get(key).and_then(Value::as_str).ok_or(Error::Unavailable)
}
fn n(v: &Value, key: &str) -> Result<i64> {
    v.get(key).and_then(Value::as_int).ok_or(Error::Unavailable)
}
fn stamp(value: &Value) -> Result<String> {
    json::digest(value)
        .map(|v| v.to_string())
        .map_err(|_| Error::Unavailable)
}

pub(super) fn verify(
    owner: &Authority,
    scope: &Scope,
    origins: &BTreeSet<String>,
    guard: &dyn PinnedPrincipal,
    prior: Option<&Value>,
    now: i64,
) -> Result<Value> {
    if !guard.still_valid() {
        return Err(Error::Unauthorized);
    }
    let identity = owner.binding("archive");
    let (through,root,coverage):(i64,String,String)=owner.db.query_row("SELECT through_sequence,archive_digest,coverage_evidence FROM source_decision_head WHERE tenant=? AND project=? AND head=? AND complete=1",params![scope.tenant,scope.project,owner.head],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional().map_err(database)?.ok_or(Error::Unavailable)?;
    if through < 0 || !ids::is_digest(&root) || !ids::is_digest(&coverage) {
        return Err(Error::Unavailable);
    }
    let initial = stamp(&json::obj([
        ("contract", json::s("writ-source-decision-archive/1")),
        ("scope", scope_value(scope)),
        ("owner", json::s(text(&identity, "owner")?)),
        ("generation", json::s(text(&identity, "generation")?)),
    ]))?;
    let mut chain = initial.clone();
    let mut references = Digest::of_bytes(b"writ-source-referring-decisions/1").to_string();
    let mut count = 0;
    let mut sequence = 0;
    let mut pinned = prior.is_none();
    let check_prior = |seq: i64, chain: &str, refs: &str, total: i64| -> Result<bool> {
        let Some(prior) = prior else { return Ok(true) };
        if text(prior, "owner")? != text(&identity, "owner")?
            || text(prior, "generation")? != text(&identity, "generation")?
        {
            return Err(Error::RevisionConflict);
        }
        if seq != n(prior, "through")? {
            return Ok(false);
        }
        if chain != text(prior, "chain")?
            || refs != text(prior, "referring_digest")?
            || total != n(prior, "referring_records")?
        {
            return Err(Error::RevisionConflict);
        }
        Ok(true)
    };
    pinned |= check_prior(0, &chain, &references, 0)?;
    let mut q=owner.db.prepare("SELECT sequence,document FROM source_decision_records WHERE tenant=? AND project=? ORDER BY sequence").map_err(database)?;
    let mut rows = q
        .query(params![scope.tenant, scope.project])
        .map_err(database)?;
    while let Some(row) = rows.next().map_err(database)? {
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        sequence += 1;
        if sequence > through || row.get::<_, i64>(0).map_err(database)? != sequence {
            return Err(Error::RevisionConflict);
        }
        let raw = row
            .get_ref(1)
            .map_err(database)?
            .as_blob()
            .map_err(|_| Error::Unavailable)?;
        if raw.len() > 65536 {
            return Err(Error::LimitExceeded);
        }
        let event = json::parse(raw).map_err(|_| Error::Unavailable)?;
        let date = text(&event, "occurred_at")?;
        if text(&event, "contract_version")? != "2.0"
            || text(&event, "event_type")? != "decision.evidence"
            || text(&event, "tenant_id")? != scope.tenant
            || !ids::is_id(text(&event, "event_id")?)
            || !ids::is_id(text(&event, "subject_id")?)
            || Timestamp::parse_strict(date).is_none_or(|t| t.unix_seconds() > now)
            || n(&event, "sequence")? != sequence
            || text(&event, "previous_hash")? != chain
            || text(&event, "event_hash")? != stamp(&event.without("event_hash"))?
        {
            return Err(Error::RevisionConflict);
        }
        let payload = event.get("payload").ok_or(Error::Unavailable)?;
        if text(payload, "contract")? != "writ-decision-source-evidence/1"
            || text(payload, "project")? != scope.project
            || !ids::is_id(text(payload, "decision_id")?)
        {
            return Err(Error::RevisionConflict);
        }
        let refs = payload
            .get("source_evidence")
            .and_then(Value::as_arr)
            .ok_or(Error::Unavailable)?;
        let mut related = false;
        for r in refs {
            let source = text(r, "source_ref")?;
            let digest = text(r, "digest")?;
            if source.is_empty() || source.len() > 4096 || !ids::is_digest(digest) {
                return Err(Error::RevisionConflict);
            }
            related |= origins.contains(source);
        }
        chain = text(&event, "event_hash")?.into();
        if related {
            references = stamp(&Value::Arr(vec![
                json::s(&references),
                json::s(text(&event, "event_id")?),
                json::s(text(payload, "decision_id")?),
                json::s(&chain),
                json::s(Digest::of_bytes(raw).as_str()),
            ]))?;
            count += 1;
        }
        pinned |= check_prior(sequence, &chain, &references, count)?;
    }
    if sequence != through || chain != root || !pinned {
        return Err(Error::RevisionConflict);
    }
    Ok(json::obj([
        ("owner", json::s(text(&identity, "owner")?)),
        ("generation", json::s(text(&identity, "generation")?)),
        ("through", Value::Int(sequence)),
        ("chain", json::s(&chain)),
        ("referring_records", Value::Int(count)),
        ("referring_digest", json::s(&references)),
        ("coverage_evidence", json::s(&coverage)),
    ]))
}
