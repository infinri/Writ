//! Post-grace owner coordination. The publication and media owners independently
//! select their state. Completed receipts alone are visible to Recall.
use super::*;
use source_deletion::Authority;
use std::collections::BTreeSet;

fn field<'a>(v: &'a Value, name: &str) -> Result<&'a str> {
    v.get(name)
        .and_then(Value::as_str)
        .ok_or(Error::Unavailable)
}
fn number(v: &Value, name: &str) -> Result<i64> {
    v.get(name)
        .and_then(Value::as_int)
        .ok_or(Error::Unavailable)
}
fn decoded(raw: &str) -> Result<Value> {
    json::parse(raw.as_bytes()).map_err(|_| Error::Unavailable)
}
fn stamp(v: &Value) -> String {
    Digest::of_bytes(v.to_json_text().as_bytes()).to_string()
}

pub(super) fn compatible_slot(label: &str, original: &Value, current: &Value) -> bool {
    original.get("original") == current.get("original")
        && original.get("revision") == current.get("revision")
        && (original.get("expected") == current.get("expected")
            || label == "selected"
                && original.get("expected") == original.get("original")
                && current.get("has_source").and_then(Value::as_bool) == Some(false))
}

impl LifecycleOwner {
    pub(super) fn purge(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        req: SourceRequest,
    ) -> Result<Value> {
        let mut f = req.fields;
        let source = take_text(&mut f, "source", 4096)?;
        let kind = take_text(&mut f, "source_kind", 16)?;
        let revision = integer(&mut f, "deletion_revision", json::MAX_SAFE_INTEGER)?;
        let decision = digest(&mut f, "receipt_digest")?;
        let purge = take_text(&mut f, "purge_id", 256)?;
        let commit = if req.preview {
            None
        } else {
            Some((
                digest(&mut f, "statement")?,
                take_text(&mut f, "confirmation", 4352)?,
                digest(&mut f, "proof_id")?,
            ))
        };
        empty(&f)?;
        let actor = &guard.principal().subject;
        let (session, session_revision) = guard.session_binding().ok_or(Error::Unauthorized)?;
        let mut db = self.open(req.preview)?;
        let behavior = if req.preview {
            TransactionBehavior::Deferred
        } else {
            TransactionBehavior::Immediate
        };
        let tx = db.transaction_with_behavior(behavior).map_err(database)?;
        let args = params![scope.tenant, scope.project, purge];
        let (review,receipt):(String,String)=tx.query_row("SELECT review,result FROM knowledge_deletion_events WHERE tenant=? AND project=? AND source_kind=? AND source=? AND revision=? AND action='schedule'",params![scope.tenant,scope.project,kind,source,revision],|r|Ok((r.get(0)?,r.get(1)?))).optional().map_err(database)?.ok_or(Error::NotFound)?;
        let scheduled = decoded(&review)?;
        let result = decoded(&receipt)?;
        if Digest::of_bytes(receipt.as_bytes()).as_str() != decision
            || field(&result, "statement")? != Digest::of_bytes(review.as_bytes()).as_str()
            || source_deletion::latest(&tx, scope, &kind, &source)?.map(|(rev, op, _, _)| (rev, op))
                != Some((revision, "schedule".into()))
        {
            return Err(Error::RevisionConflict);
        }
        let deadline = number(&result, "undo_until")?;
        let now = (self.source_time)(guard)?;
        if now < deadline {
            return Err(Error::RevisionConflict);
        }
        let prior:Option<(String,String,String,String,Option<String>)>=tx.query_row("SELECT subject,decision,plan,plan_digest,completed_evidence FROM knowledge_erasure_jobs WHERE tenant=? AND project=? AND purge_id=?",args,
            |r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?))).optional().map_err(database)?;
        let media = Authority::open("media")?;
        let archive = Authority::open("archive")?;
        let mut prepared = None;
        let plan = if let Some((subject, event, raw, digest, completed)) = prior {
            if subject != *actor
                || event != decision
                || Digest::of_bytes(raw.as_bytes()).as_str() != digest
            {
                return Err(Error::IdempotencyConflict);
            }
            if let Some(evidence) = completed {
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                return Ok(json::obj([
                    ("state", json::s("committed")),
                    ("purge_id", json::s(&purge)),
                    ("media_evidence", json::s(&evidence)),
                    ("plan_digest", json::s(&digest)),
                ]));
            }
            decoded(&raw)?
        } else {
            let busy:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM knowledge_import_jobs WHERE tenant=?1 AND project=?2 AND state='uploading') OR EXISTS(SELECT 1 FROM knowledge_reindex_jobs WHERE tenant=?1 AND project=?2 AND state IN ('building','queued'))",
                params![scope.tenant,scope.project],|r|r.get(0)).map_err(database)?;
            if busy {
                return Err(Error::RevisionConflict);
            }
            let pin = publication(&tx, scope)?;
            if field(&scheduled, "checkpoint")? != pin.digest
                || field(&scheduled, "policy")? != pin.policy
                || number(&scheduled, "generation")? != pin.generation
            {
                return Err(Error::RevisionConflict);
            }
            let inventory = self.erasure_plan(&tx, scope, guard, &kind, &source, &pin)?;
            let historic = scheduled.get("impact").ok_or(Error::Unavailable)?;
            let slots = inventory
                .report
                .get("catalog_slots")
                .and_then(Value::as_obj)
                .ok_or(Error::Unavailable)?;
            let old = historic
                .get("catalog_slots")
                .and_then(Value::as_obj)
                .ok_or(Error::Unavailable)?;
            if slots.len() != old.len()
                || field(&inventory.report, "source_members_digest")?
                    != field(historic, "source_members_digest")?
            {
                return Err(Error::RevisionConflict);
            }
            for (label, v) in slots {
                let original = old.get(label).ok_or(Error::RevisionConflict)?;
                if !compatible_slot(label, original, v) {
                    return Err(Error::RevisionConflict);
                }
            }
            let archive_pin = source_decision_archive::verify(
                &archive,
                scope,
                &inventory.origins,
                guard,
                None,
                now,
            )?;
            let plan = json::obj([
                ("scope", scope_value(scope)),
                ("subject", json::s(actor)),
                ("purge_id", json::s(&purge)),
                ("decision", json::s(&decision)),
                ("decision_archive", archive_pin),
                ("deadline", Value::Int(deadline)),
                (
                    "media_owner",
                    media
                        .binding("media")
                        .get("owner")
                        .cloned()
                        .ok_or(Error::Unavailable)?,
                ),
                (
                    "media_generation",
                    media
                        .binding("media")
                        .get("generation")
                        .cloned()
                        .ok_or(Error::Unavailable)?,
                ),
                ("source_kind", json::s(&kind)),
                ("source", json::s(&source)),
                ("slots", Value::Obj(slots.clone())),
                (
                    "origins",
                    Value::Arr(inventory.origins.iter().map(|v| json::s(v)).collect()),
                ),
                (
                    "source_members_digest",
                    json::s(field(&inventory.report, "source_members_digest")?),
                ),
            ]);
            prepared = Some(inventory);
            plan
        };
        let origins = plan
            .get("origins")
            .and_then(Value::as_arr)
            .ok_or(Error::Unavailable)?
            .iter()
            .map(|v| v.as_str().map(str::to_owned).ok_or(Error::Unavailable))
            .collect::<Result<BTreeSet<_>>>()?;
        let archive_pin = plan.get("decision_archive").ok_or(Error::Unavailable)?;
        source_decision_archive::verify(&archive, scope, &origins, guard, Some(archive_pin), now)?;
        let media_binding = media.binding("media");
        if plan.get("media_owner") != media_binding.get("owner")
            || plan.get("media_generation") != media_binding.get("generation")
        {
            return Err(Error::Unavailable);
        }
        let plan_digest = stamp(&plan);
        let slots = plan
            .get("slots")
            .and_then(Value::as_obj)
            .ok_or(Error::Unavailable)?;
        let selected = slots.get("selected").ok_or(Error::Unavailable)?;
        let pin = Publication {
            policy: field(&scheduled, "policy")?.into(),
            revision: number(selected, "revision")?,
            digest: field(selected, "original")?.into(),
            generation: number(selected, "generation")?,
        };
        if pin.digest == field(selected, "expected")? {
            return Err(Error::RevisionConflict);
        }
        let mut fences = Vec::new();
        let mut expires = i64::MAX;
        for role in ["hold", "task", "approval"] {
            let owner = Authority::open(role)?;
            expires = expires.min(owner.eligible(scope, &kind, &source, &pin, now)?);
            fences.push((role, owner));
        }
        let step = Authority::open("stepup")?;
        let step_binding = step.binding("stepup");
        let statement = stamp(&json::obj([
            ("contract", json::s("writ-source-purge/1")),
            ("plan_digest", json::s(&plan_digest)),
            ("subject", json::s(actor)),
            ("session", json::s(&session)),
            ("session_revision", Value::Int(session_revision)),
            (
                "verifier",
                step_binding
                    .get("owner")
                    .cloned()
                    .ok_or(Error::Unavailable)?,
            ),
            (
                "verifier_generation",
                step_binding
                    .get("generation")
                    .cloned()
                    .ok_or(Error::Unavailable)?,
            ),
            (
                "guards",
                Value::Arr(fences.iter().map(|(role, o)| o.binding(role)).collect()),
            ),
        ]));
        let confirmation = format!("PURGE {source}");
        let Some((approved, typed, proof)) = commit else {
            if !guard.still_valid() {
                return Err(Error::Unauthorized);
            }
            return Ok(json::obj([
                ("preview", Value::Bool(true)),
                ("statement", json::s(&statement)),
                ("confirmation", json::s(&confirmation)),
                ("plan_digest", json::s(&plan_digest)),
                ("plan", plan),
            ]));
        };
        if approved != statement || typed != confirmation {
            return Err(Error::RevisionConflict);
        }
        expires = expires.min(step.proof_expiry(&proof, &statement, now)?);
        let (expiry,resolved,evidence):(i64,bool,String)=media.db.query_row("SELECT valid_until,external_copies_resolved,evidence_digest FROM source_media_approval WHERE plan=? AND head=? AND authorize_replace=1 AND valid_from<=? AND ?<valid_until",
            params![plan_digest,media.head,now,now],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional().map_err(database)?.ok_or(Error::Unauthorized)?;
        if !ids::is_digest(&evidence) {
            return Err(Error::Unavailable);
        }
        expires = expires.min(expiry);
        let valid = || {
            guard.still_valid() && (self.source_time)(guard).is_ok_and(|t| t >= now && t < expires)
        };
        if !valid() {
            return Err(Error::Unauthorized);
        }
        if let Some(inventory) = prepared {
            tx.execute(
                "INSERT INTO knowledge_erasure_jobs VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                params![
                    scope.tenant,
                    scope.project,
                    purge,
                    kind,
                    source,
                    revision,
                    actor,
                    decision,
                    plan.to_json_text(),
                    plan_digest
                ],
            )
            .map_err(database)?;
            for (digest, origins) in inventory.members {
                for origin in origins {
                    tx.execute(
                        "INSERT INTO knowledge_erasure_members VALUES(?,?,?,?,?,?)",
                        params![
                            scope.tenant,
                            scope.project,
                            purge,
                            origin,
                            digest,
                            inventory.exclusive.contains(&digest)
                        ],
                    )
                    .map_err(database)?;
                }
            }
        }
        tx.execute(
            "INSERT INTO knowledge_erasure_proofs VALUES(?,?,?,?,?) ON CONFLICT(proof) DO NOTHING",
            params![proof, statement, scope.tenant, scope.project, purge],
        )
        .map_err(database)?;
        let bound:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM knowledge_erasure_proofs WHERE proof=? AND statement=? AND tenant=? AND project=? AND purge_id=?)",params![proof,statement,scope.tenant,scope.project,purge],|r|r.get(0)).map_err(database)?;
        if !bound || !valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(database)?;
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(database)?;
        // Another retry may have obtained the policy writer between prepare
        // and apply. Never run a completed job against a newer publication.
        let done: Option<String> = tx.query_row("SELECT completed_evidence FROM knowledge_erasure_jobs WHERE tenant=? AND project=? AND purge_id=? AND plan_digest=?",params![scope.tenant,scope.project,purge,plan_digest],|r|r.get(0)).map_err(database)?;
        if let Some(evidence) = done {
            if !valid() {
                return Err(Error::Unauthorized);
            }
            return Ok(json::obj([
                ("state", json::s("committed")),
                ("purge_id", json::s(&purge)),
                ("media_evidence", json::s(&evidence)),
                ("plan_digest", json::s(&plan_digest)),
            ]));
        }
        let active = publication(&tx, scope)?;
        let successor = active.revision == pin.revision + 1
            && active.generation == pin.generation + 1
            && active.digest == field(selected, "expected")?;
        if active.policy != pin.policy
            || !(successor
                || active.revision == pin.revision
                    && active.generation == pin.generation
                    && active.digest == pin.digest)
        {
            return Err(Error::RevisionConflict);
        }
        let schema = CatalogScope {
            tenant: &scope.tenant,
            project: &scope.project,
        };
        let mut locks = Vec::new();
        let mut budget = source_impact::MAX_CHECKPOINT_BYTES;
        for (label, v) in slots {
            if !valid() {
                return Err(Error::Unauthorized);
            }
            let path = if label == "selected" {
                self.catalog.clone().ok_or(Error::Unavailable)?
            } else {
                if !ids::is_digest(&format!("sha256:{label}")) {
                    return Err(Error::Unavailable);
                }
                let root = self.stages.as_deref().ok_or(Error::Unavailable)?;
                private_directory(root)?;
                root.join(label)
            };
            private_directory(&path)?;
            let before = ReadPin {
                checkpoint_revision: number(v, "revision")?
                    .try_into()
                    .map_err(|_| Error::Unavailable)?,
                checkpoint_digest: field(v, "original")?,
                scope: schema,
                generation: number(v, "generation")?
                    .try_into()
                    .map_err(|_| Error::Unavailable)?,
            };
            let after = field(v, "expected")?;
            let changed = before.checkpoint_digest != after;
            if changed {
                DurableCatalog::open(&path)
                    .map_err(|_| Error::Unavailable)?
                    .apply_source_erasure(before, after, &origins, label == "selected", valid)
                    .map_err(|_| Error::RevisionConflict)?;
            }
            let (lock, image) = DurableCatalog::fenced_snapshot_with_budget(&path, &mut budget)
                .map_err(|_| Error::Unavailable)?;
            locks.push(lock);
            let next = before.checkpoint_revision + u64::from(changed);
            let generation = before.generation + u64::from(changed);
            if image.checkpoint_digest().as_str() != after
                || image.revision() != next
                || image
                    .catalog()
                    .active_revision(schema)
                    .map_err(|_| Error::Unavailable)?
                    != Some(generation)
            {
                return Err(Error::RevisionConflict);
            }
            if label != "selected" {
                tx.execute("INSERT INTO knowledge_erasure_slots VALUES(?,?,?,?,?,?) ON CONFLICT(tenant,project,slot) DO UPDATE SET revision=excluded.revision,digest=excluded.digest,generation=excluded.generation",
                    params![scope.tenant,scope.project,label,i64::try_from(next).map_err(|_|Error::Unavailable)?,after,i64::try_from(generation).map_err(|_|Error::Unavailable)?]).map_err(database)?;
            }
        }
        if !valid() {
            return Err(Error::Unauthorized);
        }
        if !successor || !resolved {
            tx.commit().map_err(database)?;
            return Ok(json::obj([
                (
                    "state",
                    json::s(if !successor {
                        "awaiting_publication"
                    } else {
                        "awaiting_media"
                    }),
                ),
                ("purge_id", json::s(&purge)),
                ("plan_digest", json::s(&plan_digest)),
            ]));
        }
        let at = (self.source_time)(guard)?;
        if at < now || at >= expires {
            return Err(Error::Unauthorized);
        }
        tx.execute(
            "INSERT INTO knowledge_purge_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            params![
                scope.tenant,
                scope.project,
                purge,
                kind,
                source,
                pin.revision,
                pin.digest,
                active.revision,
                active.digest,
                active.generation,
                at
            ],
        )
        .map_err(database)?;
        tx.execute("INSERT INTO knowledge_purge_members SELECT * FROM knowledge_erasure_members WHERE tenant=? AND project=? AND purge_id=?",args).map_err(database)?;
        tx.execute("UPDATE knowledge_erasure_jobs SET completed_evidence=? WHERE tenant=? AND project=? AND purge_id=? AND completed_evidence IS NULL",params![evidence,scope.tenant,scope.project,purge]).map_err(database)?;
        if !valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(database)?;
        Ok(json::obj([
            ("state", json::s("committed")),
            ("purge_id", json::s(&purge)),
            ("media_evidence", json::s(&evidence)),
            ("plan_digest", json::s(&plan_digest)),
        ]))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn old_selected_pin_can_advance_without_changing_its_membership() {
        let original = json::obj([
            ("original", json::s("before")),
            ("expected", json::s("before")),
            ("revision", Value::Int(4)),
        ]);
        let mut current = original.as_obj().expect("object").clone();
        current.insert("expected".into(), json::s("resealed"));
        current.insert("has_source".into(), Value::Bool(false));
        assert!(compatible_slot(
            "selected",
            &original,
            &Value::Obj(current.clone())
        ));
        assert!(!compatible_slot(
            "other",
            &original,
            &Value::Obj(current.clone())
        ));
        current.insert("has_source".into(), Value::Bool(true));
        assert!(!compatible_slot(
            "selected",
            &original,
            &Value::Obj(current)
        ));
    }
}
