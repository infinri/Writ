use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};
use postgres::{Client, Transaction};
use std::sync::MutexGuard;
use writ_broker::{
    acceptance::AcceptanceCode,
    keys::MaterialDigest,
    refusal::{ConflictStage, Refusal},
    store::{StoreError, TxFailure, TxStage},
    workflow::{
        AdminChange, AdminRequest, PromotionIntent, PromotionOutcome, PromotionView, StoredEntry,
        StoredPolicy,
    },
    writ_kernel::json::{self, Value},
};

const CATEGORY: &str = "transaction protected_promotion";
fn decode(error: postgres::Error) -> StoreError {
    driver_error(CATEGORY, &error)
}
fn integrity() -> StoreError {
    unavailable(CATEGORY, "POSTGRES_INTEGRITY")
}

impl PostgresLedger {
    fn promotion_client(&self) -> Result<MutexGuard<'_, Client>, TxFailure> {
        self.client.begin_session(CATEGORY)
    }

    fn promotion_receipt_locked(
        &self,
        tx: &mut Transaction<'_>,
        key: &str,
    ) -> Result<Option<(String, PromotionOutcome)>, StoreError> {
        let e = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&e);
        let row = tx
            .query_one(
                "SELECT * FROM writ_ledger.read_promotion_receipt($1,$2,$3,$4,$5,$6)",
                &[t, p, s, g, e, &key],
            )
            .map_err(decode)?;
        self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
        let Some(fingerprint) = row.try_get("fingerprint").map_err(decode)? else {
            return Ok(None);
        };
        let workflow: &str = row.try_get("workflow").map_err(decode)?;
        let revision = row.try_get("revision").map_err(decode)?;
        Ok(Some((
            fingerprint,
            PromotionOutcome::Replayed {
                revision,
                receipt_id: format!("promotion:{workflow}:{revision}"),
            },
        )))
    }

    pub(super) fn read_promotion(
        &self,
        tenant: &str,
        key: &str,
    ) -> Result<Option<(String, PromotionOutcome)>, StoreError> {
        if tenant != self.binding.tenant() {
            return Err(unavailable(CATEGORY, "POSTGRES_SCOPE_UNAVAILABLE"));
        }
        let mut client = self.promotion_client()?;
        write_transaction(&mut client, CATEGORY, |tx| {
            self.promotion_receipt_locked(tx, key).map(Finish::Rollback)
        })
        .map_err(StoreError::from)
    }

    pub(super) fn read_verified_promotion(
        &self,
        verified: &writ_broker::ingress::VerifiedRequest,
        tenant: &str,
        key: &str,
    ) -> Result<Result<Option<(String, PromotionOutcome)>, Refusal>, StoreError> {
        if tenant != self.binding.tenant()
            || verified.request().get("project_id").and_then(Value::as_str)
                != Some(self.binding.project())
        {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let mut client = self.promotion_client()?;
        write_transaction(&mut client, CATEGORY, |tx| {
            self.verified_receipt_locked(tx, verified, key)
                .map(Finish::Rollback)
        })
        .map_err(StoreError::from)
    }

    pub(super) fn verified_receipt_locked(
        &self,
        tx: &mut Transaction<'_>,
        verified: &writ_broker::ingress::VerifiedRequest,
        key: &str,
    ) -> Result<Result<Option<(String, PromotionOutcome)>, Refusal>, StoreError> {
        let Some((id, material)) = verified.seal_key() else {
            return Ok(Err(Refusal::IngressUnauthenticated));
        };
        if json::digest(verified.request())
            .map_err(|_| integrity())?
            .as_str()
            != verified.fingerprint().as_str()
        {
            return Ok(Err(Refusal::IngressUnauthenticated));
        }
        let e = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&e);
        let row = tx.query_one(
            "SELECT epoch,seal_current FROM writ_ledger.read_sealed_receipt($1,$2,$3,$4,$5,$6,$7,$8,$9,NULL)",
            &[t,p,s,g,e,&id.as_str(),&material.as_str(),&key,&verified.fingerprint().as_str()]
        ).map_err(decode)?;
        self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
        if !row.try_get::<_, bool>("seal_current").map_err(decode)? {
            return Ok(Err(Refusal::IngressUnauthenticated));
        }
        self.promotion_receipt_locked(tx, key).map(Ok)
    }

    fn promotion_key_current(
        &self,
        tx: &mut Transaction<'_>,
        id: &str,
        material: &MaterialDigest,
    ) -> Result<bool, StoreError> {
        let e = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&e);
        let row = tx
            .query_one(
                "SELECT * FROM writ_ledger.promotion_key_current($1,$2,$3,$4,$5,$6,$7)",
                &[t, p, s, g, e, &id, &material.as_str()],
            )
            .map_err(decode)?;
        self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
        row.try_get("active").map_err(decode)
    }

    /// Discover the committed revision of an exact D-052 publisher intent after
    /// an uncertain commit. The scoped publisher login reads under the owner fence.
    pub fn evaluator_publication_revision(
        &self,
        intent: &writ_broker::evaluator_publication::EvaluatorIntent,
    ) -> Result<Option<i64>, StoreError> {
        let mut client = self.promotion_client()?;
        let e = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&e);
        write_transaction(&mut client, CATEGORY, |tx| {
            let row = tx
                .query_one(
                    "SELECT * FROM writ_ledger.read_evaluator_publication($1,$2,$3,$4,$5,$6)",
                    &[t, p, s, g, e, &intent.fingerprint()],
                )
                .map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            row.try_get("revision")
                .map(Finish::Rollback)
                .map_err(decode)
        })
        .map_err(StoreError::from)
    }

    pub(super) fn commit_evaluator(
        &self,
        change: &AdminChange<'_>,
    ) -> Result<Result<(), Refusal>, TxFailure> {
        let Some(publication) = change.publisher() else {
            return Ok(Err(Refusal::OperatorUnauthorized));
        };
        let (tenant, project, evaluator, entry) = match change.request() {
            AdminRequest::RegisterEvaluator { entry } => (
                entry
                    .get("scope")
                    .and_then(|x| x.get("tenant_id"))
                    .and_then(Value::as_str),
                entry
                    .get("scope")
                    .and_then(|x| x.get("project_id"))
                    .and_then(Value::as_str),
                entry.get("evaluator_id").and_then(Value::as_str),
                Some(
                    json::canonical(entry)
                        .map_err(|_| TxFailure::new(TxStage::Body, integrity()))?,
                ),
            ),
            AdminRequest::RevokeEvaluator {
                tenant_id,
                project_id,
                evaluator_id,
            } => (
                Some(tenant_id.as_str()),
                Some(project_id.as_str()),
                Some(evaluator_id.as_str()),
                None,
            ),
            _ => return Ok(Err(Refusal::AdminRequestInvalid)),
        };
        if (tenant, project) != (Some(self.binding.tenant()), Some(self.binding.project())) {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let (id, material) = publication
            .runner_key()
            .map_or((None, None), |(id, d)| (Some(id), Some(d.as_str())));
        let op = change.operator();
        let provenance = json::canonical(&json::obj([
            ("operator", json::s(&op.id)),
            ("issuer", json::s(&op.issuer)),
            ("channel", json::s(&op.channel)),
            ("evidence", json::s(&op.evidence_ref)),
            ("at", json::s(&change.at().to_string())),
            (
                "management",
                publication
                    .management_correlation()
                    .map_or(Value::Null, |d| json::s(d.as_str())),
            ),
        ]))
        .map_err(|_| TxFailure::new(TxStage::Body, integrity()))?;
        let ceremony = json::Digest::of_bytes(publication.ceremony().as_bytes());
        let e = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&e);
        let mut client = self.promotion_client()?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let row = tx
                .query_one(
                    "SELECT * FROM writ_ledger.publish_evaluator(
                    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
                    &[
                        t,
                        p,
                        s,
                        g,
                        e,
                        &publication.expected_revision(),
                        &evaluator,
                        &entry,
                        &id,
                        &material,
                        &ceremony.as_str(),
                        &publication.intent_sha(),
                        &provenance,
                    ],
                )
                .map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            let refusal = match row.try_get("outcome").map_err(decode)? {
                "committed" => {
                    return Ok(match publication.recheck() {
                        Ok(()) => Finish::Commit(Ok(())),
                        Err(reason) => Finish::Rollback(Err(reason)),
                    })
                }
                "key" => Refusal::Acceptance(AcceptanceCode::AttestationUnauthenticated),
                "ceremony" => Refusal::OperatorUnauthorized,
                "unknown" => Refusal::Acceptance(AcceptanceCode::EvaluatorUnregistered),
                "revoked" => Refusal::Acceptance(AcceptanceCode::EvaluatorRevoked),
                "revision" => Refusal::RegistryRevisionStale,
                _ => return Err(integrity()),
            };
            Ok(Finish::Rollback(Err(refusal)))
        })
    }

    fn promotion_view(
        &self,
        tx: &mut Transaction<'_>,
        intent: &PromotionIntent<'_>,
        witnesses: &[super::delegation::SignoffWitness<'_>],
        presenter: Option<&super::delegation::SessionPresenter<'_>>,
    ) -> Result<Result<PromotionView, Refusal>, StoreError> {
        let workflow = self.read_workflow_locked(tx, intent.key())?;
        let Some(record) = intent.record_id() else {
            return Ok(Ok(PromotionView {
                workflow,
                policy: None,
                registry: Vec::new(),
                record_consumed: false,
                consumed_attestations: Default::default(),
                signoffs: Vec::new(),
            }));
        };
        let e = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&e);
        // Envelope fields contain legacy labels. The admitted J-3 key ID
        // binds the same label to one purpose and the exact material.
        for (index, (label, digest, refusal)) in intent.signing_keys().into_iter().enumerate() {
            let purpose = if index == 0 {
                "acceptance-record"
            } else {
                "runner-attestation"
            };
            let id = format!("{purpose}/{label}");
            if !self.promotion_key_current(tx, &id, digest)? {
                return Ok(Err(refusal));
            }
        }
        let row = tx
            .query_one(
                "SELECT * FROM writ_ledger.promotion_inputs($1,$2,$3,$4,$5,$6,$7,$8)",
                &[
                    t,
                    p,
                    s,
                    g,
                    e,
                    &record,
                    &intent.attestation_ids(),
                    &intent.evaluator_ids(),
                ],
            )
            .map_err(decode)?;
        self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
        let entries = json::parse(
            row.try_get::<_, &str>("registry")
                .map_err(decode)?
                .as_bytes(),
        )
        .map_err(|_| integrity())?;
        let mut registry = Vec::new();
        for entry in entries.as_arr().ok_or_else(integrity)? {
            let field = |name| {
                entry
                    .get(name)
                    .and_then(Value::as_str)
                    .ok_or_else(integrity)
            };
            if entry.get("anchored") != Some(&Value::Bool(true)) {
                return Err(integrity());
            }
            let evaluator = field("id")?;
            let revoked = match entry.get("revoked") {
                Some(Value::Bool(b)) => *b,
                _ => return Err(integrity()),
            };
            if !revoked {
                let key = field("key")?;
                let digest = MaterialDigest::parse(field("material")?).ok_or_else(integrity)?;
                if !self.promotion_key_current(tx, &format!("runner-attestation/{key}"), &digest)? {
                    return Ok(Err(Refusal::Acceptance(
                        AcceptanceCode::AttestationUnauthenticated,
                    )));
                }
                if let Err(refusal) = intent
                    .check_evaluator_key(key, &digest)
                    .and_then(|()| intent.check_contribution_key(evaluator, key, &digest))
                {
                    return Ok(Err(refusal));
                }
            }
            registry.push((
                evaluator.to_owned(),
                StoredEntry {
                    entry: field("entry")?.to_owned(),
                    revoked,
                },
            ));
        }
        let policy = match row
            .try_get::<_, Option<String>>("requirements")
            .map_err(decode)?
        {
            None => None,
            Some(requirements) => {
                let prerequisites = json::parse(
                    row.try_get::<_, &str>("prerequisites")
                        .map_err(decode)?
                        .as_bytes(),
                )
                .map_err(|_| integrity())?;
                let mut effect_prerequisites = Vec::new();
                for (kind, list) in prerequisites.as_obj().ok_or_else(integrity)? {
                    let states = list
                        .as_arr()
                        .ok_or_else(integrity)?
                        .iter()
                        .map(|state| state.as_str().map(str::to_owned).ok_or_else(integrity))
                        .collect::<Result<Vec<_>, _>>()?;
                    effect_prerequisites.push((kind.clone(), states));
                }
                Some(StoredPolicy {
                    requirements,
                    effect_prerequisites,
                })
            }
        };
        Ok(Ok(PromotionView {
            workflow,
            policy,
            record_consumed: row.try_get("used").map_err(decode)?,
            consumed_attestations: row
                .try_get::<_, Vec<String>>("consumed")
                .map_err(decode)?
                .into_iter()
                .collect(),
            registry,
            signoffs: match self.promotion_signoffs(
                tx,
                &intent.signoff_ids(),
                intent.observed_at(),
                witnesses,
                presenter,
            )? {
                Ok(uses) => uses,
                Err(reason) => return Ok(Err(reason)),
            },
        }))
    }

    pub(super) fn commit_promotion(
        &self,
        intent: &PromotionIntent<'_>,
    ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure> {
        self.commit_presented_promotion(intent, None, &[])
    }

    pub(super) fn commit_presented_promotion(
        &self,
        intent: &PromotionIntent<'_>,
        presenter: Option<&super::delegation::SessionPresenter<'_>>,
        witnesses: &[super::delegation::SignoffWitness<'_>],
    ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure> {
        let request = intent.request();
        let scope = intent.key();
        if (scope.tenant_id.as_str(), scope.project_id.as_str())
            != (self.binding.tenant(), self.binding.project())
        {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let mut client = self.promotion_client()?;
        let e = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&e);
        write_transaction(&mut client, CATEGORY, |tx| {
            let presented = presenter
                .map(|proof| proof.authenticate(self, tx, intent.observed_at()))
                .transpose()?;
            let sealed = presented.as_ref().unwrap_or_else(|| request.verified());
            if sealed.fingerprint().as_str() != request.fingerprint() {
                return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
            }
            match self.verified_receipt_locked(tx, sealed, request.idempotency_key())? {
                Ok(Some((previous, outcome))) => {
                    return Ok(Finish::Rollback(if previous == request.fingerprint() {
                        Ok(outcome)
                    } else {
                        Err(Refusal::IdempotencyConflict)
                    }))
                }
                Err(refusal) => return Ok(Finish::Rollback(Err(refusal))),
                Ok(None) => (),
            }
            let record = intent.record_id();
            let Some((seal, material)) = request.seal_key() else {
                return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
            };
            let body = json::canonical(sealed.request()).map_err(|_| integrity())?;
            if json::Digest::of_bytes(body.as_bytes()).as_str() != request.fingerprint() {
                return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
            }
            let view = match self.promotion_view(tx, intent, witnesses, presenter)? {
                Ok(view) => view,
                Err(reason) => return Ok(Finish::Rollback(Err(reason))),
            };
            if let Err(reason) = intent.check_signed_policy(view.policy.as_ref()) {
                return Ok(Finish::Rollback(Err(reason)));
            }
            let write = match intent.check(&view) {
                Ok(write) => write,
                Err(reason) => return Ok(Finish::Rollback(Err(reason))),
            };
            let mut audit = intent.promotion_audit();
            if let Some(proof) = presenter {
                let Value::Obj(fields) = &mut audit else {
                    return Err(integrity());
                };
                fields.insert("delegation".into(), proof.audit()?);
            }
            let audit = json::canonical(&audit).map_err(|_| integrity())?;
            let row = if let Some(last) = &write.last_promotion {
                let proof = json::canonical(&intent.promotion_evidence().ok_or_else(integrity)?)
                    .map_err(|_| integrity())?;
                tx.query_one(
                    "SELECT * FROM writ_ledger.commit_protected_promotion(
                    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)",
                    &[
                        t,
                        p,
                        s,
                        g,
                        e,
                        &seal.as_str(),
                        &material.as_str(),
                        &body,
                        &last.authorization_bundle_sha,
                        &last.acceptance_policy_bundle_sha,
                        &write.attestation_ids,
                        &audit,
                        &intent.observed_at().to_string(),
                        &proof,
                        &request.grant_label(),
                        &request.grant().and_then(|grant| grant.expected_binding()),
                    ],
                )
                .map_err(decode)?
            } else {
                tx.query_one(
                    "SELECT * FROM writ_ledger.commit_ordinary_transition(
                    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
                    &[
                        t,
                        p,
                        s,
                        g,
                        e,
                        &seal.as_str(),
                        &material.as_str(),
                        &body,
                        &request.effect().authorization_bundle_sha,
                        &audit,
                        &intent.observed_at().to_string(),
                        &request.grant_label(),
                        &request.grant().and_then(|grant| grant.expected_binding()),
                    ],
                )
                .map_err(decode)?
            };
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            match row.try_get("outcome").map_err(decode)? {
                "committed" => (),
                "grant_unknown" => return Ok(Finish::Rollback(Err(Refusal::GrantUnknown))),
                "grant_revoked" => {
                    return Ok(Finish::Rollback(Err(Refusal::Approval(
                        writ_broker::approval::ApprovalCode::GrantRevoked,
                    ))))
                }
                "grant_mismatch" => return Ok(Finish::Rollback(Err(Refusal::GrantMismatch))),
                "grant_agent" => return Ok(Finish::Rollback(Err(Refusal::GrantAgentMismatch))),
                "grant_expired" => return Ok(Finish::Rollback(Err(Refusal::GrantExpired))),
                "grant_exhausted" => return Ok(Finish::Rollback(Err(Refusal::GrantExhausted))),
                "grant_conflict" => return Ok(Finish::Rollback(Err(Refusal::IdempotencyConflict))),
                "grant_authority" => {
                    return Err(unavailable(
                        CATEGORY,
                        "POSTGRES_PROMOTION_GRANT_UNAVAILABLE",
                    ))
                }
                "signoff_expired" => {
                    return Ok(Finish::Rollback(Err(Refusal::Approval(
                        writ_broker::approval::ApprovalCode::SignoffExpired,
                    ))))
                }
                "signoff" => {
                    return Ok(Finish::Rollback(Err(Refusal::Approval(
                        writ_broker::approval::ApprovalCode::SignoffMismatch,
                    ))))
                }
                "record" => {
                    return Ok(Finish::Rollback(Err(Refusal::Acceptance(
                        AcceptanceCode::RecordUnauthenticated,
                    ))))
                }
                "registry" => {
                    return Ok(Finish::Rollback(Err(Refusal::Acceptance(
                        AcceptanceCode::EvaluatorBindingMismatch,
                    ))))
                }
                "conflict" => return Ok(Finish::Rollback(Err(Refusal::IdempotencyConflict))),
                "record_replayed" => {
                    return Ok(Finish::Rollback(Err(Refusal::Acceptance(
                        AcceptanceCode::Kernel(
                            writ_broker::writ_kernel::acceptance::AcceptanceRefusal::Replayed,
                        ),
                    ))))
                }
                "attestation_replayed" => {
                    return Ok(Finish::Rollback(Err(Refusal::Acceptance(
                        AcceptanceCode::AttestationReplayed,
                    ))))
                }
                "policy" => return Ok(Finish::Rollback(Err(Refusal::PolicyDependencyMismatch))),
                "revision" => {
                    return Ok(Finish::Rollback(Err(Refusal::RevisionConflict(
                        ConflictStage::Transaction,
                    ))))
                }
                "seal" => return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated))),
                _ => return Err(integrity()),
            }
            let floor = tx
                .query_opt(
                    "SELECT * FROM writ_ledger.read_floor($1,$2,$3,$4,$5)",
                    &[t, p, s, g, e],
                )
                .map_err(decode)?;
            let floor = self
                .read_floor_row(CATEGORY, floor)?
                .ok_or_else(integrity)?;
            let checked_time = if record.is_some() {
                intent.final_quorum_check(&view, &write, floor)
            } else {
                intent.final_transition_time(floor)
            };
            let now = match checked_time {
                Ok(now) => now,
                Err(reason) => return Ok(Finish::Rollback(Err(reason))),
            };
            if let Some(proof) = presenter {
                if proof.authenticate(self, tx, now)? != *sealed {
                    return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
                }
            }
            // Reauthenticate all held issuer heads, key material and signatures
            // at final trusted time, under the same database locks as consumption.
            for u in &view.signoffs {
                let binding = &u.signoff.fields().binding;
                let current = super::delegation::signoff::source_documents(
                    self,
                    tx,
                    &binding.signoff_id,
                    witnesses,
                    now,
                    false,
                )?;
                if current != u.signoff.fields().exclusions.delegations {
                    return Ok(Finish::Rollback(Err(Refusal::Approval(
                        writ_broker::approval::ApprovalCode::SeparationViolated,
                    ))));
                }
            }
            if !write.signoff_ids.is_empty() {
                let row = tx
                    .query_one(
                        "SELECT writ_ledger.signoff_sources_fresh($1,$2,$3,$4,$5,$6,$7)",
                        &[t, p, s, g, e, &write.signoff_ids, &now.to_string()],
                    )
                    .map_err(decode)?;
                if !row.try_get::<_, bool>(0).map_err(decode)? {
                    return Ok(Finish::Rollback(Err(Refusal::Approval(
                        writ_broker::approval::ApprovalCode::SignoffExpired,
                    ))));
                }
            }
            if request.grant().is_some() {
                let expires = row.try_get::<_, &str>("grant_expires_at").map_err(decode)?;
                let expires =
                    writ_broker::store::Timestamp::parse_rfc3339(expires).ok_or_else(integrity)?;
                if now >= expires {
                    return Ok(Finish::Rollback(Err(Refusal::GrantExpired)));
                }
            }
            let raised = tx
                .query_opt(
                    "SELECT * FROM writ_ledger.raise_floor($1,$2,$3,$4,$5,$6,$7)",
                    &[
                        t,
                        p,
                        s,
                        g,
                        e,
                        &now.unix_seconds(),
                        &(now.subsec_nanos() as i32),
                    ],
                )
                .map_err(decode)?;
            if self.read_floor_row(CATEGORY, raised)? != Some(now) {
                return Err(integrity());
            }
            Ok(Finish::Commit(Ok(PromotionOutcome::Committed {
                revision: write.revision,
                receipt_id: write.receipt_id,
            })))
        })
    }
}
