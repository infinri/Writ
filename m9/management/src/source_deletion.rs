//! Reversible source exclusion. Veto owners serialize their authoritative state
//! with rollback-journal readers. Human step-up is verified by its own owner.
use super::*;
use std::env;

const UNDO_SECONDS: i64 = 7 * 24 * 60 * 60;
const FRESH_SECONDS: i64 = 5 * 60;

pub(super) fn latest(
    tx: &Transaction<'_>,
    scope: &Scope,
    kind: &str,
    source: &str,
) -> Result<Option<(i64, String, i64, i64)>> {
    tx.query_row("SELECT revision,action,happened,undo_until FROM knowledge_deletion_events WHERE tenant=? AND project=?
        AND source_kind=? AND source=? ORDER BY revision DESC LIMIT 1",params![scope.tenant,scope.project,kind,source],
        |r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))).optional().map_err(database)
}

struct Authority {
    db: Connection,
    head: i64,
    identity: String,
    generation: String,
}

impl Authority {
    fn open(role: &str) -> Result<Self> {
        let prefix = format!("WRIT_SOURCE_{}", role.to_uppercase());
        let setting =
            |suffix| env::var(format!("{prefix}_{suffix}")).map_err(|_| Error::Unavailable);
        let path = PathBuf::from(setting("DB")?);
        let identity = setting("OWNER")?;
        let generation = setting("GENERATION")?;
        if !path.is_absolute() || !ids::is_id(&identity) || !ids::is_id(&generation) {
            return Err(Error::Unavailable);
        }
        let db = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(database)?;
        db.busy_timeout(Duration::from_millis(500))
            .map_err(database)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; BEGIN")
            .map_err(database)?;
        let (app,version,mode):(i64,i64,String)=db.query_row(
            "SELECT application_id,user_version,journal_mode FROM pragma_application_id,pragma_user_version,pragma_journal_mode",
            [],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).map_err(database)?;
        if app != 1465009201
            || version != 1
            || !matches!(mode.as_str(), "delete" | "truncate" | "persist")
        {
            return Err(Error::Unavailable);
        }
        let head=db.query_row("SELECT head FROM source_authority WHERE single=1 AND kind=? AND identity=? AND generation=?",
            params![role,identity,generation],|r|r.get(0)).map_err(database)?;
        Ok(Self {
            db,
            head,
            identity,
            generation,
        })
    }

    fn binding(&self, role: &str) -> Value {
        json::obj([
            ("role", json::s(role)),
            ("owner", json::s(&self.identity)),
            ("generation", json::s(&self.generation)),
            ("head", Value::Int(self.head)),
        ])
    }

    fn eligible(
        &self,
        scope: &Scope,
        kind: &str,
        source: &str,
        pin: &Publication,
        now: i64,
    ) -> Result<i64> {
        self.db.query_row("SELECT valid_until FROM source_eligibility WHERE tenant=? AND project=? AND source_kind=? AND source=?
            AND head=? AND policy_digest=? AND checkpoint_digest=? AND generation=? AND blocked=0 AND valid_from<=? AND ?<valid_until",
            params![scope.tenant,scope.project,kind,source,self.head,pin.policy,pin.digest,pin.generation,now,now],|r|r.get(0))
            .optional().map_err(database)?.ok_or(Error::Unavailable)
    }

    fn proof_expiry(&self, proof: &str, statement: &str, now: i64) -> Result<i64> {
        self.db.query_row("SELECT min(expires,authenticated_at+?1) FROM source_stepup
            WHERE proof_id=?2 AND statement=?3 AND head=?4 AND revoked=0 AND authenticated_at<=?5 AND ?5<min(expires,authenticated_at+?1)",
            params![FRESH_SECONDS,proof,statement,self.head,now],|r|r.get(0))
            .optional().map_err(database)?.ok_or(Error::Unauthorized)
    }
}

fn return_receipt(raw: &str) -> Result<Value> {
    let Value::Obj(mut receipt) = json::parse(raw.as_bytes()).map_err(|_| Error::Unavailable)?
    else {
        return Err(Error::Unavailable);
    };
    receipt.insert(
        "receipt_digest".into(),
        json::s(Digest::of_bytes(raw.as_bytes()).as_str()),
    );
    Ok(Value::Obj(receipt))
}

impl LifecycleOwner {
    pub(super) fn deletion_audit(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        mut fields: Map,
    ) -> Result<Value> {
        let source = take_text(&mut fields, "source", 4096)?;
        let kind = take_text(&mut fields, "source_kind", 16)?;
        let revision = integer(&mut fields, "deletion_revision", json::MAX_SAFE_INTEGER)?;
        let expected = digest(&mut fields, "receipt_digest")?;
        empty(&fields)?;
        let mut db = self.open(true)?;
        let tx = db.transaction().map_err(database)?;
        // The audit survives removal of the source catalog entry. Resolve using the
        // recorded scope and original reference rather than the current index.
        let (review,receipt):(String,String)=tx.query_row("SELECT review,result FROM knowledge_deletion_events WHERE tenant=? AND project=?
            AND revision=? AND source_kind=? AND source=? AND statement=json_extract(result,'$.statement')
            AND source_kind=json_extract(review,'$.source_kind') AND source=json_extract(review,'$.source') AND json_extract(result,'$.source')=source
            AND json_extract(result,'$.subject')=subject AND json_extract(result,'$.action')=action AND json_extract(result,'$.deletion_revision')=revision
            AND json_extract(result,'$.happened')=happened AND json_extract(result,'$.undo_until')=undo_until
            AND json_extract(review,'$.subject')=subject AND json_extract(review,'$.scope.tenant')=tenant AND json_extract(review,'$.scope.project')=project
            AND json_extract(review,'$.action')=action AND json_extract(review,'$.idempotency_key')=request_key AND json_extract(review,'$.expected_deletion_revision')+1=revision",
            params![scope.tenant,scope.project,revision,kind,source],|r|Ok((r.get(0)?,r.get(1)?))).optional().map_err(database)?.ok_or(Error::NotFound)?;
        let receipt_digest = Digest::of_bytes(receipt.as_bytes());
        if receipt_digest.as_str() != expected {
            return Err(Error::RevisionConflict);
        }
        let receipt = json::parse(receipt.as_bytes()).map_err(|_| Error::Unavailable)?;
        if receipt.get("statement").and_then(Value::as_str)
            != Some(Digest::of_bytes(review.as_bytes()).as_str())
        {
            return Err(Error::RevisionConflict);
        }
        let review = json::parse(review.as_bytes()).map_err(|_| Error::Unavailable)?;
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        Ok(json::obj([
            ("scope", scope_value(scope)),
            ("advisory", Value::Bool(true)),
            ("receipt_digest", json::s(&expected)),
            ("receipt", receipt),
            (
                "impact",
                review.get("impact").cloned().ok_or(Error::Unavailable)?,
            ),
        ]))
    }

    pub(super) fn change_deletion(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        req: SourceRequest,
    ) -> Result<Value> {
        let mut fields = req.fields;
        let actor = &guard.principal().subject;
        let request = request_digest(scope, actor, &req.operation, &fields);
        let reference = take_text(&mut fields, "source_ref", 4096)?;
        let expected = integer(
            &mut fields,
            "expected_deletion_revision",
            json::MAX_SAFE_INTEGER - 1,
        )?;
        let key = take_text(&mut fields, "idempotency_key", 64)?;
        let schedule = req.operation == "knowledge.source.schedule_delete";
        let action = if schedule { "schedule" } else { "undo" };
        let commit = if req.preview {
            None
        } else {
            Some((
                digest(&mut fields, "statement")?,
                take_text(&mut fields, "confirmation", 4352)?,
                if schedule {
                    Some(digest(&mut fields, "proof_id")?)
                } else {
                    None
                },
            ))
        };
        empty(&fields)?;
        let mut db = self.open(req.preview)?;
        let tx = db
            .transaction_with_behavior(if req.preview {
                TransactionBehavior::Deferred
            } else {
                TransactionBehavior::Immediate
            })
            .map_err(database)?;
        let (kind, source) = identity(&tx, scope, &reference)?;
        if commit.is_some() {
            let prior:Option<(String,String)>=tx.query_row("SELECT request_digest,result FROM knowledge_deletion_events WHERE tenant=? AND project=? AND subject=? AND request_key=?",
                params![scope.tenant,scope.project,actor,key],|r|Ok((r.get(0)?,r.get(1)?))).optional().map_err(database)?;
            if let Some((previous, receipt)) = prior {
                if previous != request.as_str() {
                    return Err(Error::IdempotencyConflict);
                }
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                return return_receipt(&receipt);
            }
        }
        let pin = publication(&tx, scope)?;
        let prior = latest(&tx, scope, &kind, &source)?;
        let now = crate::recall::now(guard).map_err(crate::recall::map)?;
        let (revision, phase, previous_time, previous_until) =
            prior.unwrap_or((0, String::new(), 0, 0));
        if revision != expected
            || now < previous_time
            || schedule == (phase == "schedule")
            || !schedule && now >= previous_until
        {
            return Err(Error::RevisionConflict);
        }
        let (session, session_revision) = guard.session_binding().ok_or(Error::Unauthorized)?;
        let mut bindings = Vec::new();
        let mut fences = Vec::new();
        let mut expires = if schedule { i64::MAX } else { previous_until };
        let impact = if schedule {
            let mut report = self.deletion_impact(&tx, scope, guard, &kind, &source, &pin)?;
            if let Value::Obj(fields) = &mut report {
                if let Some(Value::Obj(recall)) = fields.get_mut("recall") {
                    recall.remove("recorded_at"); // wall-clock scan time, independent of the verified graph head
                }
            }
            for role in ["hold", "task", "approval"] {
                let owner = Authority::open(role)?;
                expires = expires.min(owner.eligible(scope, &kind, &source, &pin, now)?);
                bindings.push(owner.binding(role));
                fences.push(owner);
            }
            report
        } else {
            Value::Null
        };
        let step = if schedule {
            Some(Authority::open("stepup")?)
        } else {
            None
        };
        // Challenge issuance may advance the verifier's head. Bind its identity and
        // generation here; the final use checks the proof at its then-current head.
        let verifier = step.as_ref().map_or(Value::Null, |v| {
            json::obj([
                ("owner", json::s(&v.identity)),
                ("generation", json::s(&v.generation)),
            ])
        });
        let confirmation = format!(
            "{} {source}",
            if schedule { "DELETE" } else { "UNDO DELETE" }
        );
        let statement_value = json::obj([
            ("contract", json::s("writ-source-deletion/1")),
            ("scope", scope_value(scope)),
            ("subject", json::s(actor)),
            ("session", json::s(&session)),
            ("session_revision", Value::Int(session_revision)),
            ("action", json::s(action)),
            ("source_kind", json::s(&kind)),
            ("source", json::s(&source)),
            ("source_ref", json::s(&reference)),
            ("expected_deletion_revision", Value::Int(expected)),
            ("idempotency_key", json::s(&key)),
            ("confirmation", json::s(&confirmation)),
            ("policy", json::s(&pin.policy)),
            ("checkpoint", json::s(&pin.digest)),
            ("generation", Value::Int(pin.generation)),
            ("authorities", Value::Arr(bindings)),
            ("stepup_verifier", verifier),
            ("impact", impact),
            ("undo_seconds", Value::Int(UNDO_SECONDS)),
        ]);
        let statement = Digest::of_bytes(statement_value.to_json_text().as_bytes());
        let Some((reviewed, typed, proof)) = commit else {
            return Ok(json::obj([
                ("preview", Value::Bool(true)),
                ("scope", scope_value(scope)),
                ("operation", json::s(action)),
                ("source", json::s(&source)),
                ("statement", json::s(statement.as_str())),
                ("confirmation", json::s(&confirmation)),
                ("review", statement_value),
            ]));
        };
        if reviewed != statement.as_str() || typed != confirmation {
            return Err(Error::RevisionConflict);
        }
        if let (Some(owner), Some(id)) = (&step, &proof) {
            expires = expires.min(owner.proof_expiry(id, &reviewed, now)?);
        }
        let at = crate::recall::now(guard).map_err(crate::recall::map)?;
        if at < now || at >= expires {
            return Err(Error::Unauthorized);
        }
        let deadline = if schedule {
            at.checked_add(UNDO_SECONDS).ok_or(Error::Unavailable)?
        } else {
            previous_until
        };
        let previous:Option<String>=tx.query_row("SELECT result FROM knowledge_deletion_events WHERE tenant=? AND project=? AND source_kind=? AND source=? AND revision=?",
            params![scope.tenant,scope.project,kind,source,revision],|r|r.get(0)).optional().map_err(database)?;
        let previous = previous.map_or_else(
            || Digest::of_bytes(b"writ-source-deletion-audit/1"),
            |receipt| Digest::of_bytes(receipt.as_bytes()),
        );
        let receipt = json::obj([
            ("previous", json::s(previous.as_str())),
            ("subject", json::s(actor)),
            ("scope", scope_value(scope)),
            ("source", json::s(&source)),
            ("source_kind", json::s(&kind)),
            ("action", json::s(action)),
            ("deletion_revision", Value::Int(revision + 1)),
            ("happened", Value::Int(at)),
            ("undo_until", Value::Int(deadline)),
            ("statement", json::s(&reviewed)),
        ]);
        tx.execute("INSERT INTO knowledge_deletion_events(tenant,project,source_kind,source,revision,action,subject,request_key,request_digest,statement,proof_id,happened,undo_until,review,result)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",params![scope.tenant,scope.project,kind,source,revision+1,action,actor,key,request.as_str(),reviewed,proof,at,deadline,statement_value.to_json_text(),receipt.to_json_text()]).map_err(database)?;
        let final_time = crate::recall::now(guard).map_err(crate::recall::map)?;
        if final_time < at || final_time >= expires {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(database)?;
        drop(fences);
        drop(step);
        return_receipt(&receipt.to_json_text())
    }
}
