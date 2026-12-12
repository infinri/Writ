//! Read the allowlisted portion of a scoped, owner-verified workflow archive.
use super::*;
use rusqlite::OptionalExtension;

fn sequence(mut fields: Map) -> Result<i64> {
    let seq = fields
        .remove("sequence")
        .and_then(|v| v.as_int())
        .filter(|n| (1..=json::MAX_SAFE_INTEGER).contains(n))
        .ok_or(Error::InvalidRequest)?;
    if !fields.is_empty() {
        return Err(Error::InvalidRequest);
    }
    Ok(seq)
}

pub(super) fn attempt(db: &Connection, scope: &Scope, fields: Map) -> Result<Value> {
    let seq = sequence(fields)?;
    let (raw, digest): (String,String) = db.query_row(
        "SELECT facts,archive_sha256 FROM audit_workflow_attempts a JOIN audit_workflow_source s USING(ledger_id)
         WHERE s.single=1 AND a.tenant=? AND a.project=? AND a.sequence=?",
        (&scope.tenant,&scope.project,seq), |r| Ok((r.get(0)?,r.get(1)?)))
        .optional().map_err(unavailable)?.ok_or(Error::NotFound)?;
    let mut facts = json::parse(raw.as_bytes()).map_err(|_| Error::Unavailable)?;
    let Value::Obj(ref mut fields) = facts else {
        return Err(Error::Unavailable);
    };
    if fields.remove("seq") != Some(Value::Int(seq))
        || fields.remove("tenant_id") != Some(json::s(&scope.tenant))
        || fields.remove("project_id") != Some(json::s(&scope.project))
        || fields.remove("at") != Some(Value::Null)
        || fields.len() != 12
        || !is_digest(&format!("sha256:{digest}"))
        || !matches!(
            fields.get("outcome").and_then(Value::as_str),
            Some("refused" | "unknown")
        )
        || !matches!(fields.get("grant_presented"), Some(Value::Bool(_)))
        || !fields
            .get("request_fingerprint")
            .and_then(Value::as_str)
            .is_some_and(is_digest)
        || !fields
            .get("revision")
            .and_then(Value::as_int)
            .is_some_and(|v| v >= 0)
        || !["workflow_id", "refusal_code"]
            .iter()
            .all(|k| fields.get(*k).and_then(Value::as_str).is_some_and(token))
        || ![
            "from_state",
            "to_state",
            "request_id",
            "record_id",
            "decision_reason",
        ]
        .iter()
        .all(|k| {
            fields
                .get(*k)
                .is_some_and(|v| v == &Value::Null || v.as_str().is_some_and(token))
        })
        || !fields.get("decision_status").is_some_and(|v| {
            v == &Value::Null
                || matches!(
                    v.as_str(),
                    Some("allow" | "deny" | "require_approval" | "invalid" | "unavailable")
                )
        })
        || (fields.get("decision_status") == Some(&Value::Null))
            != (fields.get("decision_reason") == Some(&Value::Null))
    {
        return Err(Error::Unavailable);
    }
    fields.insert("sequence".into(), Value::Int(seq));
    fields.insert("archive_sha256".into(), json::s(&digest));
    Ok(facts)
}

fn valid_authorization(data: &Value) -> bool {
    if data == &Value::Null {
        return true;
    }
    data.as_obj().is_some_and(|o| o.len() == 3)
        && data
            .get("authorization_policy")
            .and_then(Value::as_str)
            .is_some_and(is_digest)
        && data
            .get("grant_sha256")
            .is_some_and(|g| g == &Value::Null || g.as_str().is_some_and(is_digest))
        && data
            .get("criteria")
            .and_then(Value::as_arr)
            .is_some_and(|rows| {
                rows.iter().all(|c| {
                    c.as_obj().is_some_and(|o| o.len() == 9)
                        && ["criterion", "evaluation", "evaluator"]
                            .iter()
                            .all(|k| c.get(*k).and_then(Value::as_str).is_some_and(token))
                        && ["attestation", "signoff"].iter().all(|k| {
                            c.get(*k)
                                .is_some_and(|v| v == &Value::Null || v.as_str().is_some_and(token))
                        })
                        && c.get("reported_mandatory")
                            .and_then(Value::as_bool)
                            .is_some()
                        && matches!(
                            c.get("trust").and_then(Value::as_str),
                            Some("M" | "H" | "E" | "U" | "MA")
                        )
                        && matches!(
                            c.get("reported_result").and_then(Value::as_str),
                            Some("pass" | "fail" | "unknown" | "stale" | "waived")
                        )
                        && c.get("resolved_evidence")
                            .and_then(Value::as_arr)
                            .is_some_and(|ds| ds.iter().all(|d| d.as_str().is_some_and(is_digest)))
                })
            })
}

pub(super) fn read(db: &Connection, scope: &Scope, fields: Map) -> Result<Value> {
    let seq = sequence(fields)?;
    db.execute_batch("BEGIN").map_err(unavailable)?;
    let mut data = db.query_row(
        "SELECT workflow_id,cause,previous_state,next_state,revision,receipt_id,consumed_record,fingerprint,archive_sha256
         FROM audit_workflow_events e JOIN audit_workflow_source s USING(ledger_id)
         WHERE s.single=1 AND e.tenant=? AND e.project=? AND e.sequence=?",
        (&scope.tenant, &scope.project, seq),
        |row| {
            let optional = |i| row.get::<_, Option<String>>(i).map(|v| v.map_or(Value::Null, Value::Str));
            Ok(json::obj([
                ("sequence", Value::Int(seq)), ("workflow_id", optional(0)?),
                ("cause", optional(1)?), ("previous_state", optional(2)?),
                ("next_state", optional(3)?), ("revision", Value::Int(row.get(4)?)),
                ("receipt_id", optional(5)?), ("consumed_record", optional(6)?),
                ("fingerprint", optional(7)?), ("archive_sha256", optional(8)?),
            ]))
        },
    ).optional().map_err(unavailable)?.ok_or(Error::NotFound)?;
    let proof: Option<(String,String,String,String)> = db.query_row(
        "SELECT attestations,signoffs,archive_sha256,authorization FROM audit_workflow_proofs WHERE tenant=? AND project=? AND sequence=?",
        (&scope.tenant,&scope.project,seq), |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)))
        .optional().map_err(unavailable)?;
    let evidence = proof
        .map(
            |(attestations, signoffs, digest, authorization)| -> Result<Value> {
                let authorization =
                    json::parse(authorization.as_bytes()).map_err(|_| Error::Unavailable)?;
                if !valid_authorization(&authorization) {
                    return Err(Error::Unavailable);
                }
                let attestations =
                    json::parse(attestations.as_bytes()).map_err(|_| Error::Unavailable)?;
                let signoffs = json::parse(signoffs.as_bytes()).map_err(|_| Error::Unavailable)?;
                if !attestations.as_arr().is_some_and(|rows| {
                    rows.len() <= 256 && rows.iter().all(|v| v.as_str().is_some_and(token))
                }) || !signoffs.as_arr().is_some_and(|rows| {
                    rows.len() <= 256
                        && rows.iter().all(|v| {
                            v.as_obj().is_some_and(|obj| {
                                obj.len() == 2
                                    && ["signoff", "criterion"].iter().all(|key| {
                                        obj.get(*key).and_then(Value::as_str).is_some_and(token)
                                    })
                            })
                        })
                }) || !is_digest(&format!("sha256:{digest}"))
                {
                    return Err(Error::Unavailable);
                }
                Ok(json::obj([
                    ("attestations", attestations),
                    ("human_signoffs", signoffs),
                    ("authorization", authorization),
                    ("archive_sha256", json::s(&digest)),
                ]))
            },
        )
        .transpose()?
        .unwrap_or(Value::Null);
    let Value::Obj(ref mut object) = data else {
        return Err(Error::Unavailable);
    };
    object.insert("consumed_evidence".into(), evidence);
    Ok(data)
}
