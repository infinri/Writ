//! Verify a lifecycle issuer's independently pinned history and request binding.
//! Verification uses the relying transaction. The caller holds the
//! authoritative head current through commit. Revocations and reviewer enrollment
//! come from the same SQLite transaction. Host proposals cannot nominate the authority or head.

use crate::writ_kernel::contracts::ActionRequest;
use crate::writ_kernel::json::{self, obj, s, Digest, Value};
use crate::writ_kernel::time::Timestamp;
use rusqlite::{params, Connection, Transaction};
use writ_broker::human::{signoff_separation, PrincipalKind, SubjectId};
use writ_broker::ingress::{verify_ingress_keyed, IngressBindings, Seal, VerifiedRequest};
use writ_broker::keys::{KeyId, KeyPurpose, KeySource, MaterialDigest};

use crate::delegation::lifecycle::{Row, Transition};
use crate::delegation::{
    derive_delegation, record_value, session_value, valid_label, Delegation, SessionBinding,
    SessionScope,
};
use crate::delegation_store::{load, ScopedLog, StoreError, MAX_REVISIONS};

/// Installation-selected identity, scoped to one ledger and issuer generation.
pub struct Authority<'a> {
    /// Independently admitted ledger identity.
    pub ledger: &'a str,
    /// Dedicated lifecycle writer identity.
    pub issuer: &'a str,
    /// Ingress adapter realm for this issuer.
    pub realm: &'a str,
    /// Provisioned issuer epoch.
    pub generation: u32,
    /// Tenant and project authorized for this writer.
    pub scope: SessionScope<'a>,
    /// Dedicated lifecycle sealing key.
    pub key: &'a KeyId,
    /// Distinct key for the admitted host adapter.
    pub ingress_key: &'a KeyId,
}

/// Verification inputs from the relying transaction.
pub struct Verifier<'a> {
    /// Current admitted key source.
    pub keys: &'a dyn KeySource,
    /// Trusted transaction time.
    pub now: Timestamp,
}

/// A revision and digest from the current issuer transaction or a held fence.
/// A saved copy alone cannot establish freshness.
pub struct Head {
    /// Latest committed scope revision.
    pub revision: u64,
    /// Digest of the ordered event prefix.
    pub history: Digest,
}

fn event_value(row: Row<'_>) -> Value {
    let (op, member) = match row.transition {
        Transition::Open { binding, parent } => (
            "open",
            record_value(&crate::delegation::SessionRecord {
                binding,
                parent,
                active: true,
            }),
        ),
        Transition::Close(session) => ("close", session_value(session)),
    };
    obj([
        ("operation", s(op)),
        ("member", member),
        ("revision", Value::Int(row.revision as i64)),
    ])
}

impl Authority<'_> {
    fn binding(&self) -> Result<Value, StoreError> {
        if self.generation == 0
            || self.issuer == self.realm
            || self.key == self.ingress_key
            || ![
                self.ledger,
                self.issuer,
                self.realm,
                self.scope.tenant,
                self.scope.project,
            ]
            .into_iter()
            .all(valid_label)
        {
            return Err(StoreError::Authority);
        }
        Ok(obj([
            ("ledger", s(self.ledger)),
            ("issuer", s(self.issuer)),
            ("generation", Value::Int(self.generation.into())),
            ("realm", s(self.realm)),
            ("tenant", s(self.scope.tenant)),
            ("project", s(self.scope.project)),
        ]))
    }

    /// Digest of revision zero for this exact issuer epoch and scope.
    pub fn empty_history(&self) -> Result<Digest, StoreError> {
        json::digest(&obj([
            ("contract", s("writ-session-history/1")),
            ("binding", self.binding()?),
        ]))
        .map_err(|_| StoreError::Authority)
    }

    /// Compute a successor commitment from independently obtained lifecycle facts.
    pub fn next_history(&self, previous: &Head, row: Row<'_>) -> Result<Digest, StoreError> {
        if row.scope != self.scope
            || row.revision > MAX_REVISIONS
            || previous.revision.checked_add(1) != Some(row.revision)
        {
            return Err(StoreError::Authority);
        }
        json::digest(&obj([
            ("contract", s("writ-session-event/1")),
            ("binding", self.binding()?),
            ("previous", s(previous.history.as_str())),
            ("event", event_value(row)),
        ]))
        .map_err(|_| StoreError::Authority)
    }

    /// The exact head assertion signed by the dedicated lifecycle writer.
    pub fn head_document(&self, head: &Head) -> Result<Value, StoreError> {
        if head.revision > MAX_REVISIONS {
            return Err(StoreError::Authority);
        }
        Ok(obj([
            ("contract", s("writ-session-head/1")),
            ("binding", self.binding()?),
            ("principal", obj([("verified_by", s(self.issuer))])),
            ("revision", Value::Int(head.revision as i64)),
            ("history", s(head.history.as_str())),
        ]))
    }

    fn verify(
        &self,
        tx: &Transaction<'_>,
        verifier: &Verifier<'_>,
        document: &Value,
        seal: &Value,
    ) -> Result<MaterialDigest, StoreError> {
        let mut bindings = IngressBindings::new();
        if !bindings.bind(self.issuer, self.key.clone()) {
            return Err(StoreError::Authority);
        }
        let verified =
            verify_ingress_keyed(document, Some(seal), verifier.keys, &bindings, verifier.now)
                .map_err(|_| StoreError::Authority)?;
        let (id, material) = verified.seal_key().ok_or(StoreError::Authority)?;
        Self::require_current_key(tx, id, material)?;
        Ok(material.clone())
    }

    pub(super) fn require_current_key(
        tx: &Transaction<'_>,
        id: &KeyId,
        material: &MaterialDigest,
    ) -> Result<(), StoreError> {
        let registered: bool = tx.query_row(
            "SELECT EXISTS (SELECT 1 FROM key_registry WHERE key_id=?1 AND material_digest=?2 AND purpose='ingress')",
            (id.as_str(),material.as_str()), |r| r.get(0))?;
        if !registered
            || crate::keys::revoked_in(tx, id, material).map_err(|_| StoreError::Authority)?
        {
            return Err(StoreError::Authority);
        }
        Ok(())
    }

    fn current_log(&self, tx: &Connection, current: &Head) -> Result<ScopedLog, StoreError> {
        let rev = u32::try_from(current.revision).map_err(|_| StoreError::Authority)?;
        let admitted: bool = tx.query_row(
            "SELECT EXISTS (SELECT 1 FROM delegation_authorities a
             JOIN meta m ON m.key='ledger_id' AND m.value=a.ledger
             WHERE a.tenant=?1 AND a.project=?2 AND a.ledger=?3 AND a.issuer=?4 AND a.realm=?5
             AND a.generation=?6 AND a.writer_key=?7 AND a.ingress_key=?8
             AND a.revision=?9 AND a.history=?10)",
            params![
                self.scope.tenant,
                self.scope.project,
                self.ledger,
                self.issuer,
                self.realm,
                self.generation,
                self.key.as_str(),
                self.ingress_key.as_str(),
                rev,
                current.history.as_str()
            ],
            |r| r.get(0),
        )?;
        if !admitted {
            return Err(StoreError::Authority);
        }
        let log = load(tx, self.scope)?;
        if log.through != current.revision {
            return Err(StoreError::RevisionConflict {
                current: log.through,
            });
        }
        log.snapshot(self.scope)?;
        let mut head = Head {
            revision: 0,
            history: self.empty_history()?,
        };
        for row in log.rows(self.scope) {
            head = Head {
                revision: row.revision,
                history: self.next_history(&head, row)?,
            };
        }
        if head.history != current.history {
            return Err(StoreError::Authority);
        }
        Ok(log)
    }

    fn authenticated_successor(
        &self,
        tx: &Transaction<'_>,
        verifier: &Verifier<'_>,
        previous: &Head,
        row: Row<'_>,
        seal: &Value,
    ) -> Result<(Head, bool), StoreError> {
        let next = Head {
            revision: row.revision,
            history: self.next_history(previous, row)?,
        };
        self.verify(tx, verifier, &self.head_document(&next)?, seal)?;
        if let Ok(log) = self.current_log(tx, &next) {
            if log.rows(self.scope).last() == Some(row) {
                return Ok((next, true));
            }
            return Err(StoreError::Authority);
        }
        self.current_log(tx, previous)?;
        Ok((next, false))
    }

    fn persist_successor(
        &self,
        db: &Connection,
        previous: &Head,
        row: Row<'_>,
        next: &Head,
    ) -> Result<(), StoreError> {
        super::delegation_store::append_checked(db, self.scope, previous.revision, row.transition)?;
        let changed = db.execute(
            "UPDATE delegation_authorities SET revision=?3,history=?4
             WHERE tenant=?1 AND project=?2 AND revision=?5 AND history=?6",
            params![
                self.scope.tenant,
                self.scope.project,
                next.revision as i64,
                next.history.as_str(),
                previous.revision as i64,
                previous.history.as_str()
            ],
        )?;
        if changed != 1 {
            return Err(StoreError::Authority);
        }
        self.current_log(db, next)?;
        Ok(())
    }

    /// Authenticate and append the next event inside an enclosing workflow.
    /// A savepoint also rolls back partial state when the caller handles a refusal.
    pub fn append(
        &self,
        tx: &mut Transaction<'_>,
        verifier: &Verifier<'_>,
        previous: &Head,
        row: Row<'_>,
        successor_seal: &Value,
    ) -> Result<Head, StoreError> {
        let (next, replay) =
            self.authenticated_successor(tx, verifier, previous, row, successor_seal)?;
        if !replay {
            let save = tx.savepoint()?;
            self.persist_successor(&save, previous, row, &next)?;
            save.commit()?;
        }
        Ok(next)
    }

    /// Build the exact document the adapter seals for a delegated action. Extracting
    /// the nested ActionRequest invalidates the seal, and the envelope itself cannot
    /// enter the existing broker as a schema-valid ActionRequest.
    pub fn ingress_document(
        &self,
        action: &Value,
        connection: SessionBinding<'_>,
        members: &Value,
    ) -> Result<Value, StoreError> {
        let parsed = ActionRequest::from_value(action).map_err(|_| StoreError::Authority)?;
        if connection.scope != self.scope
            || connection.session.generation == 0
            || parsed.principal.verified_by != self.realm
            || parsed.tenant_id != self.scope.tenant
            || parsed.project_id != self.scope.project
            || parsed.session_id != connection.session.id
            || parsed.principal.id != connection.principal
            || parsed.agent_id.as_deref() != Some(connection.agent)
        {
            return Err(StoreError::Authority);
        }
        Ok(obj([
            (
                "contract",
                s(writ_broker::ingress::DELEGATED_ACTION_CONTRACT),
            ),
            ("members", members.clone()),
            ("authority", self.binding()?),
            ("principal", obj([("verified_by", s(self.realm))])),
            ("session", session_value(connection.session)),
            ("action_request", action.clone()),
        ]))
    }

    /// A detached, versioned binding to the broker's complete authenticated request.
    /// A separate pinned writer attests the chain. A changed ActionRequest needs
    /// a new proof, including when only the request's idempotency key changes.
    pub fn request_document(
        &self,
        request: &VerifiedRequest,
        chain: &Digest,
    ) -> Result<Value, StoreError> {
        Ok(obj([
            ("contract", s("writ-delegated-request/1")),
            ("binding", self.binding()?),
            ("principal", obj([("verified_by", s(self.issuer))])),
            ("request", s(request.fingerprint().as_str())),
            ("chain", s(chain.as_str())),
        ]))
    }
}

/// Service input pinned to an admitted connection and an externally current
/// head. The caller holds that head current through the operation.
pub struct Preparation<'a> {
    /// Exact session generation registered when this connection opened.
    pub connection: SessionBinding<'a>,
    /// Issuer's held current head.
    pub current: &'a Head,
    /// Issuer's seal over that exact head.
    pub head_seal: &'a Value,
    /// J-6 request constructed by the service with null delegation fields.
    pub base: Value,
}

/// Documents to transmit to the independent issuer for request attestation.
pub struct PreparedRequest {
    /// Complete versioned envelope including the canonical action.
    pub envelope: Value,
    /// Service ingress seal over the envelope.
    pub ingress_seal: Value,
    /// Issuer document binding both the envelope and the exact lineage.
    pub attestation: Value,
}

impl Authority<'_> {
    fn prepare(
        &self,
        tx: &Transaction<'_>,
        verifier: &Verifier<'_>,
        input: Preparation<'_>,
        lifetime: std::time::Duration,
    ) -> Result<PreparedRequest, StoreError> {
        let issuer_material = self.verify(
            tx,
            verifier,
            &self.head_document(input.current)?,
            input.head_seal,
        )?;
        let log = self.current_log(tx, input.current)?;
        let snapshot = log.snapshot(self.scope)?;
        let Delegation::Available(chain) = derive_delegation(input.connection, &snapshot) else {
            return Err(StoreError::Authority);
        };
        let leaf = chain.members().last().ok_or(StoreError::Authority)?;
        let Value::Obj(mut fields) = input.base else {
            return Err(StoreError::Authority);
        };
        for field in ["agent_id", "parent_session_id"] {
            if fields.get(field) != Some(&Value::Null) {
                return Err(StoreError::Authority);
            }
        }
        fields.insert("agent_id".into(), s(leaf.binding.agent));
        fields.insert(
            "parent_session_id".into(),
            leaf.parent.map_or(Value::Null, |p| s(p.id)),
        );
        let envelope =
            self.ingress_document(&Value::Obj(fields), leaf.binding, &chain.encoded_members())?;
        let material = verifier
            .keys
            .issuing_named_key(
                KeyPurpose::Ingress,
                self.ingress_key,
                verifier.now,
                lifetime,
            )
            .map_err(|_| StoreError::Authority)?;
        Self::require_current_key(tx, self.ingress_key, material.digest())?;
        if material.digest() == &issuer_material {
            return Err(StoreError::Authority);
        }
        let ingress_seal = Seal::create_keyed(
            &envelope,
            self.realm,
            self.ingress_key,
            material.ingress().ok_or(StoreError::Authority)?,
        )
        .ok_or(StoreError::Authority)?
        .to_value();
        let mut bindings = IngressBindings::new();
        if !bindings.bind(self.realm, self.ingress_key.clone()) {
            return Err(StoreError::Authority);
        }
        let verified = verify_ingress_keyed(
            &envelope,
            Some(&ingress_seal),
            verifier.keys,
            &bindings,
            verifier.now,
        )
        .map_err(|_| StoreError::Authority)?;
        let attestation = self.request_document(&verified, chain.fingerprint())?;
        Ok(PreparedRequest {
            envelope,
            ingress_seal,
            attestation,
        })
    }
}

/// Proofs for the issuer's current history and this exact sealed request.
pub struct Evidence<'a> {
    /// Service-admitted exact session, independent of the presented request.
    pub connection: SessionBinding<'a>,
    /// Canonical ActionRequest checked against its ingress seal.
    pub request: &'a Value,
    /// Complete ordered records from the presented sealed envelope.
    pub members: &'a Value,
    /// Head from the held issuer transaction or fence.
    pub current: &'a Head,
    /// Lifecycle issuer seal over the current head.
    pub head_seal: &'a Value,
    /// Lifecycle issuer seal over the complete request fingerprint and chain.
    pub request_seal: &'a Value,
    /// Host adapter seal over the ActionRequest.
    pub ingress_seal: &'a Value,
}

/// Proofs held by the trusted relying integration during a human ceremony.
/// The ceremony's observed time and authenticated actor come from its owner.
pub struct CeremonyProof<'a> {
    /// Independently admitted issuer.
    pub authority: &'a Authority<'a>,
    /// Key source admitted by the owning service.
    pub keys: &'a dyn KeySource,
    /// Exact session, signed request and live issuer head.
    pub evidence: &'a Evidence<'a>,
}

impl CeremonyProof<'_> {
    pub(super) fn presented_parties(
        &self,
        tx: &Transaction<'_>,
        fingerprint: &str,
        now: Timestamp,
    ) -> Result<Vec<SubjectId>, StoreError> {
        let bound = self.authority.authenticated_action(
            tx,
            &Verifier {
                keys: self.keys,
                now,
            },
            self.evidence,
        )?;
        if bound.request.fingerprint().as_str() != fingerprint {
            return Err(StoreError::Authority);
        }
        Ok(bound.excluded)
    }

    pub(super) fn require_grant(
        &self,
        tx: &Transaction<'_>,
        label: Option<&str>,
        fingerprint: &str,
        now: Timestamp,
    ) -> Result<Result<(), writ_broker::refusal::Refusal>, crate::BodyError> {
        use rusqlite::OptionalExtension;
        use writ_broker::refusal::Refusal;
        let Some(label) = label else {
            return Ok(Err(Refusal::GrantMismatch));
        };
        let row: Option<(String,String,String)> = tx.query_row(
            "SELECT g.request_id,d.issuer,d.subject FROM approval_grants g JOIN approval_decisions d
             ON d.request_id=g.request_id AND d.grant_label=g.label AND d.challenge_id=g.challenge_id AND d.verdict='approved'
             WHERE g.label=?1", [label], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?;
        let Some((id, issuer, subject)) = row else {
            return Ok(Err(Refusal::GrantMismatch));
        };
        let Some((approval, writ_broker::approval::ApprovalStatus::Approved)) =
            crate::approval_store::load_request(tx, &id)?
        else {
            return Ok(Err(Refusal::GrantMismatch));
        };
        if approval.fields().request_fingerprint != fingerprint {
            return Ok(Err(Refusal::GrantMismatch));
        }
        match self.permits_request(tx, &approval, &SubjectId::new(&issuer, &subject), now) {
            Ok(()) => Ok(Ok(())),
            Err(StoreError::Sqlite(error)) => Err(error.into()),
            Err(_) => Ok(Err(Refusal::Approval(
                writ_broker::approval::ApprovalCode::SeparationViolated,
            ))),
        }
    }

    pub(super) fn permits_request(
        &self,
        tx: &Transaction<'_>,
        request: &writ_broker::approval::ApprovalRequest,
        actor: &SubjectId,
        now: Timestamp,
    ) -> Result<(), StoreError> {
        let verified = self.authority.authenticated_action(
            tx,
            &Verifier {
                keys: self.keys,
                now,
            },
            self.evidence,
        )?;
        if request.fields().request_fingerprint != verified.request.fingerprint().as_str()
            || request.session_lineage() != Some(&verified.context)
        {
            return Err(StoreError::Authority);
        }
        let enrollment =
            crate::approval_store::enrollment(tx, actor).map_err(|_| StoreError::Authority)?;
        request
            .check_reviewer(actor, enrollment.as_ref())
            .map_err(|_| StoreError::Separation)
    }
}

/// Read-only result of checking the scoped journal, each exact-generation
/// member, the bound request, the registered keys and both seals.
/// The leaf is the sole agent eligible for grant matching. Ancestors contribute
/// exclusions only.
pub struct SeparatedLeaf<'a> {
    agent: &'a str,
    lineage: Digest,
}

impl SeparatedLeaf<'_> {
    /// Sole authenticated agent eligible for grant use.
    pub fn agent(&self) -> &str {
        self.agent
    }

    /// Durable grant and approval lineage binding, including issuer, realm,
    /// ledger, scope and exact generations. Independent of the request ID.
    pub fn lineage(&self) -> &Digest {
        &self.lineage
    }

    /// Refuse a missing, legacy, ancestral or otherwise different binding.
    pub fn require_lineage(&self, stored: Option<&str>) -> Result<(), StoreError> {
        if stored == Some(self.lineage.as_str()) {
            Ok(())
        } else {
            Err(StoreError::Authority)
        }
    }
}

struct AuthenticatedAction {
    request: VerifiedRequest,
    excluded: Vec<SubjectId>,
    lineage: Digest,
    context: Value,
}

impl Authority<'_> {
    fn authenticated_action(
        &self,
        tx: &Transaction<'_>,
        verifier: &Verifier<'_>,
        evidence: &Evidence<'_>,
    ) -> Result<AuthenticatedAction, StoreError> {
        let connection = evidence.connection;
        let request = evidence.request;
        let issuer_material = self.verify(
            tx,
            verifier,
            &self.head_document(evidence.current)?,
            evidence.head_seal,
        )?;
        let log = self.current_log(tx, evidence.current)?;
        let snapshot = log.snapshot(self.scope)?;
        let Delegation::Available(chain) = derive_delegation(connection, &snapshot) else {
            return Err(StoreError::Authority);
        };
        let mut ingress = IngressBindings::new();
        if !ingress.bind(self.realm, self.ingress_key.clone()) {
            return Err(StoreError::Authority);
        }
        if evidence.members != &chain.encoded_members() {
            return Err(StoreError::Authority);
        }
        let document = self.ingress_document(request, connection, evidence.members)?;
        let request = verify_ingress_keyed(
            &document,
            Some(evidence.ingress_seal),
            verifier.keys,
            &ingress,
            verifier.now,
        )
        .map_err(|_| StoreError::Authority)?;
        let action =
            ActionRequest::from_value(evidence.request).map_err(|_| StoreError::Authority)?;
        let (request_key, material) = request.seal_key().ok_or(StoreError::Authority)?;
        Self::require_current_key(tx, request_key, material)?;
        if material == &issuer_material
            || request_key == self.key
            || action.parent_session_id.as_deref()
                != chain.members().last().and_then(|r| r.parent.map(|s| s.id))
        {
            return Err(StoreError::Authority);
        }
        self.verify(
            tx,
            verifier,
            &self.request_document(&request, chain.fingerprint())?,
            evidence.request_seal,
        )?;
        let excluded: Vec<_> = chain
            .members()
            .iter()
            .flat_map(|r| {
                [
                    SubjectId::new(self.realm, r.binding.principal),
                    SubjectId::new(self.realm, r.binding.agent),
                ]
            })
            .collect();
        let lineage = json::digest(&obj([
            ("contract", s("writ-grant-lineage/1")),
            ("binding", self.binding()?),
            ("chain", s(chain.fingerprint().as_str())),
        ]))
        .map_err(|_| StoreError::Authority)?;
        let context = obj([
            ("contract", s("writ-approval-lineage/1")),
            ("binding", self.binding()?),
            ("lineage", s(lineage.as_str())),
            ("members", chain.encoded_members()),
        ]);
        Ok(AuthenticatedAction {
            request,
            excluded,
            lineage,
            context,
        })
    }

    /// Rebuild the chain and return its grant binding for the indicated reviewer.
    /// The ceremony owner authenticates that reviewer, verifies the challenge and
    /// permissions, and compares the binding within the same committing transaction.
    pub fn separation_binding<'view>(
        &self,
        tx: &'view Transaction<'_>,
        verifier: &Verifier<'_>,
        evidence: &'view Evidence<'_>,
        actor: &SubjectId,
    ) -> Result<SeparatedLeaf<'view>, StoreError> {
        let bound = self.authenticated_action(tx, verifier, evidence)?;
        let subject = crate::approval_store::subject_record(tx, actor)
            .map_err(|_| StoreError::Authority)?
            .ok_or(StoreError::Separation)?;
        if subject.kind != PrincipalKind::Human || subject.check_active(verifier.now).is_err() {
            return Err(StoreError::Separation);
        }
        let enrollment =
            crate::approval_store::enrollment(tx, actor).map_err(|_| StoreError::Authority)?;
        signoff_separation(actor, enrollment.as_ref(), &bound.excluded)
            .map_err(|_| StoreError::Separation)?;
        Ok(SeparatedLeaf {
            agent: evidence.connection.agent,
            lineage: bound.lineage,
        })
    }
}

/// G4 historical contexts have no trusted chain. A provisioned realm owns
/// separation-dependent operations regardless of whether a caller names a
/// parent; the caller cannot opt out by dropping host identity labels.
pub(crate) fn admitted_realm(
    db: &Connection,
    tenant: &str,
    project: &str,
) -> Result<Option<String>, crate::BodyError> {
    use rusqlite::OptionalExtension;
    match crate::meta_value(db, "schema_version")?.as_deref() {
        Some(
            crate::SCHEMA_VERSION_V6
            | crate::EVALUATOR_LAB_SCHEMA_VERSION
            | crate::QUORUM_SCHEMA_VERSION
            | crate::WAIVER_SCHEMA_VERSION,
        ) => return Ok(None),
        None => return Err(crate::BodyError::Integrity),
        // Version 7 and its validated derivatives carry the same authority table.
        Some(_) => {}
    }
    let authority: Option<(String, String)> = db
        .query_row(
            "SELECT ledger,realm FROM delegation_authorities WHERE tenant=?1 AND project=?2",
            (tenant, project),
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    match authority {
        Some((ledger, realm))
            if crate::meta_value(db, "ledger_id")?.as_deref() == Some(&ledger) =>
        {
            Ok(Some(realm))
        }
        Some(_) => Err(crate::BodyError::Integrity),
        None => {
            let retained: bool = db.query_row(
                "SELECT EXISTS(SELECT 1 FROM delegation_scopes WHERE tenant=?1 AND project=?2)",
                (tenant, project),
                |r| r.get(0),
            )?;
            if retained {
                Err(crate::BodyError::Integrity)
            } else {
                Ok(None)
            }
        }
    }
}

impl crate::SqliteLedger {
    /// Evaluate an issuer-attested action against the active policy and the
    /// workflow revision in this transaction. Only a real require-approval
    /// decision can persist the frozen context; no permit or grant is issued.
    pub fn record_delegated_approval(
        &self,
        authority: &Authority<'_>,
        keys: &dyn KeySource,
        observed: writ_broker::clock::ObservedTime,
        policy: &writ_broker::policy::SharedPolicy<'_>,
        evidence: &Evidence<'_>,
    ) -> Result<Result<String, StoreError>, writ_broker::store::TxFailure> {
        self.transact("delegated_approval_request", |tx| {
            let authenticated = match authority.authenticated_action(
                tx,
                &Verifier {
                    keys,
                    now: observed.at(),
                },
                evidence,
            ) {
                Ok(bound) => bound,
                Err(StoreError::Sqlite(e)) => return Err(e.into()),
                Err(reason) => return Ok(crate::End::Rollback(Err(reason))),
            };
            let revision = match writ_broker::execute::execution_workflow(evidence.request) {
                Ok(Some(key)) => crate::workflow::read_workflow(
                    tx,
                    &key.tenant_id,
                    &key.project_id,
                    &key.workflow_id,
                )?
                .map(|w| w.revision),
                Ok(None) => Some(0),
                Err(_) => None,
            };
            let Some(revision) =
                revision.and_then(crate::writ_kernel::contracts::StateRevision::new)
            else {
                return Ok(crate::End::Rollback(Err(StoreError::Authority)));
            };
            let Some(request) = writ_broker::approval_store::delegated_approval_request(
                &authenticated.request,
                &policy.trusted_inputs(revision),
                observed,
                &authenticated.context,
            ) else {
                return Ok(crate::End::Rollback(Err(StoreError::Authority)));
            };
            let id = request.request_id().to_owned();
            if let Some((old, _)) = crate::approval_store::load_request(tx, &id)? {
                if old.fields().request_fingerprint == request.fields().request_fingerprint
                    && old.fields().policy_bundle_sha == request.fields().policy_bundle_sha
                    && old.session_lineage() == request.session_lineage()
                {
                    return Ok(crate::End::Rollback(Ok(id)));
                }
                return Ok(crate::End::Rollback(Err(StoreError::Authority)));
            }
            crate::approval_store::insert_pending(tx, &request)?;
            Ok(crate::End::Commit(Ok(id)))
        })
    }

    /// Authenticate the current journal under the ledger owner's fence and
    /// issue a host seal for precisely that connection, action and lineage.
    pub fn prepare_session_request(
        &self,
        authority: &Authority<'_>,
        keys: &dyn KeySource,
        observed: &writ_broker::clock::ObservedTime,
        input: Preparation<'_>,
        lifetime: std::time::Duration,
    ) -> Result<Result<PreparedRequest, StoreError>, writ_broker::store::TxFailure> {
        let verifier = Verifier {
            keys,
            now: observed.at(),
        };
        self.transact("prepare_session_request", |tx| {
            match authority.prepare(tx, &verifier, input, lifetime) {
                Ok(prepared) => Ok(crate::End::Commit(Ok(prepared))),
                Err(StoreError::Sqlite(error)) => Err(error.into()),
                Err(reason) => Ok(crate::End::Rollback(Err(reason))),
            }
        })
    }

    /// Store an issuer-signed lifecycle change under the actual ledger owner epoch.
    /// On unknown commit, presenting the exact successor again is idempotent.
    /// An installation must have admitted the issuer independently beforehand.
    pub fn record_session_event(
        &self,
        authority: &Authority<'_>,
        keys: &dyn KeySource,
        observed: &writ_broker::clock::ObservedTime,
        previous: &Head,
        row: Row<'_>,
        seal: &Value,
    ) -> Result<Result<Head, StoreError>, writ_broker::store::TxFailure> {
        let verifier = Verifier {
            keys,
            now: observed.at(),
        };
        self.transact("session_event", |tx| {
            let checked = (|| {
                let (next, replay) =
                    authority.authenticated_successor(tx, &verifier, previous, row, seal)?;
                if !replay {
                    authority.persist_successor(tx, previous, row, &next)?;
                }
                Ok(next)
            })();
            match checked {
                Ok(next) => Ok(crate::End::Commit(Ok(next))),
                Err(StoreError::Sqlite(error)) => Err(error.into()),
                Err(reason) => Ok(crate::End::Rollback(Err(reason))),
            }
        })
    }
}

impl writ_broker::execute::DelegatedGrantLedger for crate::SqliteLedger {
    type Proof<'a> = CeremonyProof<'a>;

    fn authenticate_delegated(
        &self,
        proof: &CeremonyProof<'_>,
        now: writ_broker::clock::ObservedTime,
    ) -> Result<Result<VerifiedRequest, writ_broker::refusal::Refusal>, writ_broker::store::TxFailure>
    {
        self.transact("delegated_execution", |tx| {
            match proof.authority.authenticated_action(
                tx,
                &Verifier {
                    keys: proof.keys,
                    now: now.at(),
                },
                proof.evidence,
            ) {
                Ok(bound) => Ok(crate::End::Commit(Ok(bound.request))),
                Err(StoreError::Sqlite(error)) => Err(error.into()),
                Err(_) => Ok(crate::End::Rollback(Err(
                    writ_broker::refusal::Refusal::IngressUnauthenticated,
                ))),
            }
        })
    }

    fn reserve_delegated(
        &self,
        request: &writ_broker::grants::ReserveRequest<'_>,
        proof: &CeremonyProof<'_>,
        now: writ_broker::clock::ObservedTime,
    ) -> Result<
        Result<writ_broker::grants::ReserveOutcome, writ_broker::refusal::Refusal>,
        writ_broker::store::TxFailure,
    > {
        self.reserve_for(request, Some((proof, now.at())))
    }

    fn dispatch_delegated(
        &self,
        intent: &writ_broker::execute::DispatchIntent<'_>,
        proof: &CeremonyProof<'_>,
        now: writ_broker::clock::ObservedTime,
    ) -> Result<
        Result<writ_broker::execute::Dispatched, writ_broker::refusal::Refusal>,
        writ_broker::store::TxFailure,
    > {
        self.dispatch_for(intent, Some((proof, now.at())))
    }
}

/// Exact, independently held proofs for every governed source request naming
/// one signoff. The ledger determines the required set from its stored rows.
pub struct SignoffProofs<'a> {
    /// Signoff named by the verified acceptance record.
    pub signoff_id: &'a str,
    /// One proof per distinct governed source fingerprint.
    pub sources: &'a [CeremonyProof<'a>],
}

impl SignoffProofs<'_> {
    // A terminal retry needs the exact two original signatures and the same
    // envelope. Its already committed result does not grant another use.
    fn signature_binding(source: &CeremonyProof<'_>) -> Result<Value, StoreError> {
        json::digest(&obj([
            ("adapter", source.evidence.ingress_seal.clone()),
            ("issuer", source.evidence.request_seal.clone()),
        ]))
        .map(|digest| s(digest.as_str()))
        .map_err(|_| StoreError::Authority)
    }

    pub(super) fn matches_committed(&self, signoff: &writ_broker::approval::SignoffFields) -> bool {
        let frozen = &signoff.exclusions.delegations;
        if signoff.binding.signoff_id != self.signoff_id
            || self.sources.is_empty()
            || self.sources.len() != frozen.len()
        {
            return false;
        }
        let mut checked = std::collections::BTreeSet::new();
        self.sources.iter().all(|source| {
            let evidence = source.evidence;
            let Ok(envelope) = source.authority.ingress_document(
                evidence.request,
                evidence.connection,
                evidence.members,
            ) else {
                return false;
            };
            let Ok(fingerprint) = json::digest(&envelope) else {
                return false;
            };
            let Some(doc) = frozen.get(fingerprint.as_str()) else {
                return false;
            };
            let Ok(signatures) = Self::signature_binding(source) else {
                return false;
            };
            doc.get("signatures") == Some(&signatures)
                && checked.insert(fingerprint.as_str().to_owned())
        })
    }

    pub(super) fn apply(
        &self,
        tx: &Transaction<'_>,
        binding: &writ_broker::approval::NewSignoff,
        now: Timestamp,
        exclusions: &mut writ_broker::approval::SignoffExclusions,
    ) -> Result<(), StoreError> {
        let realm = admitted_realm(tx, &binding.tenant_id, &binding.project_id)
            .map_err(|error| match error {
                crate::BodyError::Sql(sql) => StoreError::Sqlite(sql),
                _ => StoreError::Authority,
            })?
            .ok_or(StoreError::Authority)?;
        if self.signoff_id != binding.signoff_id || self.sources.is_empty() {
            return Err(StoreError::Authority);
        }
        let mut checked = std::collections::BTreeMap::new();
        for source in self.sources {
            let authority = source.authority;
            if authority.realm != realm
                || authority.scope.tenant != binding.tenant_id
                || authority.scope.project != binding.project_id
            {
                return Err(StoreError::Authority);
            }
            let bound = authority.authenticated_action(
                tx,
                &Verifier {
                    keys: source.keys,
                    now,
                },
                source.evidence,
            )?;
            let fingerprint = bound.request.fingerprint().as_str().to_owned();
            if checked.insert(fingerprint, (source, bound)).is_some() {
                return Err(StoreError::Authority);
            }
        }
        let mut statement = tx.prepare(
            "SELECT request_fingerprint, requester_subject, agent_issuer, agent_subject
             FROM signoff_requests WHERE signoff_id=?1 AND tenant_id=?2 AND project_id=?3
             AND requester_issuer=?4 ORDER BY request_fingerprint",
        )?;
        let mut rows = statement.query((
            &binding.signoff_id,
            &binding.tenant_id,
            &binding.project_id,
            &realm,
        ))?;
        while let Some(row) = rows.next()? {
            let fp: String = row.get(0)?;
            let (source, bound) = checked.remove(&fp).ok_or(StoreError::Authority)?;
            let connection = source.evidence.connection;
            if row.get::<_, String>(1)? != connection.principal
                || row.get::<_, Option<String>>(2)?.as_deref() != Some(&realm)
                || row.get::<_, Option<String>>(3)?.as_deref() != Some(connection.agent)
            {
                return Err(StoreError::Authority);
            }
            let (pairs, remaining) = bound.excluded.as_chunks::<2>();
            if !remaining.is_empty() {
                return Err(StoreError::Authority);
            }
            for [principal, agent] in pairs {
                exclusions.requesters.push(principal.clone());
                exclusions.agents.push(agent.clone());
            }
            exclusions.delegations.insert(
                fp,
                obj([
                    ("contract", s("writ-signoff-source/1")),
                    ("lineage", bound.context),
                    ("signatures", Self::signature_binding(source)?),
                ]),
            );
        }
        if !checked.is_empty() || exclusions.delegations.is_empty() {
            return Err(StoreError::Authority);
        }
        crate::approval_store::extend_linked_signoff_subjects(tx, exclusions)?;
        *exclusions = std::mem::take(exclusions).normalized();
        Ok(())
    }
}
