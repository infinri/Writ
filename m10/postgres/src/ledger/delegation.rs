//! The independently admitted lifecycle verifier owns only the issuer journal.
pub(super) mod signoff;
use super::PostgresLedger;
use crate::session_chain::{
    lifecycle::{Row, Snapshot, Transition},
    record_value, session_value, SessionBinding, SessionRecord, SessionRef, SessionScope,
};
use crate::{driver_error, unavailable, write_transaction, Finish};
use postgres::Transaction;
pub use signoff::SignoffWitness;
use writ_broker::{
    clock::{observe, EffectiveClock},
    ingress::{verify_ingress_keyed, IngressBindings, VerifiedRequest},
    keys::{KeyId, KeySource},
    store::{StoreError, Timestamp, TxFailure, TxStage},
    writ_kernel::json::{self, obj, s, Digest, Value},
};

const CATEGORY: &str = "transaction session_lifecycle";
fn invalid() -> StoreError {
    unavailable(CATEGORY, "POSTGRES_SESSION_AUTHORITY")
}
fn decode(e: postgres::Error) -> StoreError {
    driver_error(CATEGORY, &e)
}
fn text<'a>(doc: &'a Value, k: &str) -> Result<&'a str, StoreError> {
    doc.get(k).and_then(Value::as_str).ok_or_else(invalid)
}
fn field<'a>(doc: &'a Value, k: &str) -> Result<&'a Value, StoreError> {
    doc.get(k).ok_or_else(invalid)
}
fn digest(doc: &Value) -> Result<Digest, StoreError> {
    json::digest(doc).map_err(|_| invalid())
}
fn session(doc: &Value) -> Result<SessionRef<'_>, StoreError> {
    let id = text(doc, "id")?;
    let generation = doc
        .get("generation")
        .and_then(Value::as_int)
        .and_then(|v| u32::try_from(v).ok())
        .ok_or_else(invalid)?;
    let session = SessionRef { id, generation };
    if generation == 0 || session_value(session) != *doc {
        return Err(invalid());
    }
    Ok(session)
}
fn parse_event<'a>(doc: &'a Value, scope: SessionScope<'a>) -> Result<Row<'a>, StoreError> {
    let n = doc
        .get("revision")
        .and_then(Value::as_int)
        .and_then(|v| u64::try_from(v).ok())
        .filter(|n| (1..=4096).contains(n))
        .ok_or_else(invalid)?;
    let op = text(doc, "operation")?;
    let member = field(doc, "member")?;
    let transition = match op {
        "open" => {
            let binding = SessionBinding {
                scope,
                session: session(field(member, "session")?)?,
                principal: text(member, "principal")?,
                agent: text(member, "agent")?,
            };
            let parent = match field(member, "parent")? {
                Value::Null => None,
                doc => Some(session(doc)?),
            };
            if record_value(&SessionRecord {
                binding,
                parent,
                active: true,
            }) != *member
            {
                return Err(invalid());
            }
            Transition::Open { binding, parent }
        }
        "close" => Transition::Close(session(member)?),
        _ => return Err(invalid()),
    };
    if doc.as_obj().is_none_or(|m| m.len() != 3) {
        return Err(invalid());
    }
    Ok(Row {
        revision: n,
        scope,
        transition,
    })
}

struct Prefix {
    binding: Value,
    floor: Timestamp,
    issuer_key: KeyId,
    host_key: KeyId,
    events: Vec<Value>,
    history: String,
}

impl Prefix {
    fn scope(&self) -> Result<SessionScope<'_>, StoreError> {
        Ok(SessionScope {
            tenant: text(&self.binding, "tenant")?,
            project: text(&self.binding, "project")?,
        })
    }
    fn replay(&self) -> Result<Snapshot<'_>, StoreError> {
        let scope = self.scope()?;
        let rows = self
            .events
            .iter()
            .map(|v| parse_event(v, scope))
            .collect::<Result<Vec<_>, _>>()?;
        Snapshot::replay(scope, rows.len() as u64, 4096, rows).map_err(|_| invalid())
    }
    fn next(&self, previous: &str, event: &Value) -> Result<Digest, StoreError> {
        digest(&obj([
            ("contract", s("writ-session-event/1")),
            ("binding", self.binding.clone()),
            ("previous", s(previous)),
            ("event", event.clone()),
        ]))
    }
    fn head(&self, revision: usize, history: &str) -> Result<Value, StoreError> {
        Ok(obj([
            ("contract", s("writ-session-head/1")),
            ("binding", self.binding.clone()),
            (
                "principal",
                obj([("verified_by", s(text(&self.binding, "issuer")?))]),
            ),
            ("revision", Value::Int(revision as i64)),
            ("history", s(history)),
        ]))
    }
    fn load(ledger: &PostgresLedger, tx: &mut Transaction<'_>) -> Result<Self, StoreError> {
        let epoch = Some(ledger.epoch);
        let args = ledger.binding.params(&epoch);
        let row = tx
            .query_one(
                "SELECT * FROM writ_ledger.session_prefix($1,$2,$3,$4,$5)",
                &args,
            )
            .map_err(decode)?;
        ledger.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
        let binding = json::parse(
            row.try_get::<_, &str>("binding")
                .map_err(decode)?
                .as_bytes(),
        )
        .map_err(|_| invalid())?;
        let issuer_key =
            KeyId::parse(row.try_get("writer_key").map_err(decode)?).ok_or_else(invalid)?;
        let host_key =
            KeyId::parse(row.try_get("host_key").map_err(decode)?).ok_or_else(invalid)?;
        let raw = row.try_get::<_, Vec<String>>("events").map_err(decode)?;
        let events = raw
            .iter()
            .map(|v| json::parse(v.as_bytes()).map_err(|_| invalid()))
            .collect::<Result<Vec<_>, _>>()?;
        // session_prefix holds the epoch lock. A newer observation made before
        // that lock must fence even a read-only promotion receipt replay.
        let floor = tx
            .query_opt(
                "SELECT epoch,floor_s,floor_ns FROM writ_ledger.read_floor($1,$2,$3,$4,$5)",
                &args,
            )
            .map_err(decode)?;
        let floor = ledger
            .read_floor_row(CATEGORY, floor)?
            .ok_or_else(invalid)?;
        let prefix = Self {
            binding,
            floor,
            issuer_key,
            host_key,
            events,
            history: row.try_get("history").map_err(decode)?,
        };
        if prefix.issuer_key == prefix.host_key
            || text(&prefix.binding, "issuer")? == text(&prefix.binding, "realm")?
            || prefix.binding.as_obj().is_none_or(|m| m.len() != 6)
            || ["tenant", "project", "issuer", "realm", "ledger"]
                .into_iter()
                .any(|k| !text(&prefix.binding, k).is_ok_and(crate::session_chain::valid_label))
            || prefix
                .binding
                .get("generation")
                .and_then(Value::as_int)
                .and_then(|x| u32::try_from(x).ok())
                .is_none_or(|v| v == 0)
            || (
                text(&prefix.binding, "tenant")?,
                text(&prefix.binding, "project")?,
            ) != (ledger.binding.tenant(), ledger.binding.project())
        {
            return Err(invalid());
        }
        let mut history = digest(&obj([
            ("contract", s("writ-session-history/1")),
            ("binding", prefix.binding.clone()),
        ]))?;
        for event in &prefix.events {
            history = prefix.next(history.as_str(), event)?;
        }
        if history.as_str() != prefix.history {
            return Err(invalid());
        }
        prefix.replay()?;
        Ok(prefix)
    }
    fn verify(
        &self,
        doc: &Value,
        seal: &Value,
        keys: &dyn KeySource,
        now: Timestamp,
    ) -> Result<VerifiedRequest, StoreError> {
        if now < self.floor {
            return Err(invalid());
        }
        let mut bindings = IngressBindings::new();
        if !bindings.bind(text(&self.binding, "issuer")?, self.issuer_key.clone()) {
            return Err(invalid());
        }
        verify_ingress_keyed(doc, Some(seal), keys, &bindings, now).map_err(|_| invalid())
    }
}

/// Independently authenticated verifier for an installation's scoped lifecycle writer.
pub struct PostgresSessionIssuer<'a> {
    ledger: &'a PostgresLedger,
    keys: &'a dyn KeySource,
    clock: &'a dyn EffectiveClock,
}
impl<'a> PostgresSessionIssuer<'a> {
    /// Pin the existing issuer login, key source and trusted clock at startup.
    pub fn new(
        ledger: &'a PostgresLedger,
        keys: &'a dyn KeySource,
        clock: &'a dyn EffectiveClock,
    ) -> Self {
        Self {
            ledger,
            keys,
            clock,
        }
    }
    /// Apply one M5b event only after verifying the signed successor over the
    /// complete current prefix. An exact latest retry returns its history digest.
    pub fn append(
        &self,
        previous: &str,
        event: &Value,
        head_seal: &Value,
    ) -> Result<String, TxFailure> {
        let mut ledger = self.ledger;
        let now = observe(self.clock, &mut ledger)
            .map_err(|_| TxFailure::new(TxStage::Begin, invalid()))?
            .at();
        let mut client = self.ledger.client.begin_session(CATEGORY)?;
        let epoch = Some(self.ledger.epoch);
        let [t, p, s, g, e] = self.ledger.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let mut prefix = Prefix::load(self.ledger, tx)?;
            let history = prefix.next(previous, event)?;
            let replay = prefix.events.last() == Some(event) && prefix.history == history.as_str();
            if !replay && previous != prefix.history {
                return Err(invalid());
            }
            if !replay {
                prefix.events.push(event.clone());
                prefix.replay()?;
            }
            let head = prefix.head(prefix.events.len(), history.as_str())?;
            let signed = prefix.verify(&head, head_seal, self.keys, now)?;
            let (id, material) = signed.seal_key().ok_or_else(invalid)?;
            let body = json::canonical(event).map_err(|_| invalid())?;
            let row = tx
                .query_one(
                    "SELECT * FROM writ_ledger.append_session_head($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                    &[
                        t,
                        p,
                        s,
                        g,
                        e,
                        &previous,
                        &history.as_str(),
                        &body,
                        &id.as_str(),
                        &material.as_str(),
                    ],
                )
                .map_err(decode)?;
            self.ledger
                .verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            if !row.try_get::<_, bool>("advanced").map_err(decode)? {
                return Err(invalid());
            }
            let final_time = self.clock.read().map_err(|_| invalid())?.effective;
            if final_time < now || prefix.verify(&head, head_seal, self.keys, final_time)? != signed
            {
                return Err(invalid());
            }
            let floor = tx.query_opt(
                "SELECT epoch,floor_s,floor_ns FROM writ_ledger.raise_floor($1,$2,$3,$4,$5,$6,$7)",
                &[t,p,s,g,e,&final_time.unix_seconds(),&(final_time.subsec_nanos() as i32)]
            ).map_err(decode)?;
            if self.ledger.read_floor_row(CATEGORY, floor)? != Some(final_time) {
                return Err(invalid());
            }
            Ok(Finish::Commit(history.as_str().to_owned()))
        })
    }
}

/// Authenticated service connection and independent current-head fence. The
/// installation holds both through promotion. Identity labels from a request
/// cannot construct this guard via the worker's submission API.
pub trait CurrentSession: Sync {
    /// Connection's service-bound principal, agent, scope and generation.
    fn connection(&self) -> SessionBinding<'_>;
    /// Issuer's independently current signed high-water mark.
    fn head(&self) -> (&Value, &Value);
}
/// The service, configured once on the worker, locates its authenticated
/// connection and pins the issuer before handing the request to the broker.
pub trait SessionSource: Sync {
    /// Pin every source connection for the specified signoffs together. An
    /// absent, extra or duplicate governed source refuses use. Ordinary
    /// signoffs have an empty proof set.
    fn signoff_witnesses(&self, _ids: &[&str]) -> Result<Vec<SignoffWitness<'_>>, Refusal> {
        Ok(Vec::new())
    }
    /// Hold the authenticated leaf and current issuer head until dropped.
    fn current(
        &self,
        envelope: &Value,
    ) -> Result<Box<dyn CurrentSession + '_>, writ_broker::refusal::Refusal>;
}
/// Constructed by the configured worker from separately verified inputs.
pub struct SessionPresenter<'a> {
    pub(super) current: &'a dyn CurrentSession,
    pub(super) envelope: &'a Value,
    pub(super) host_seal: &'a Value,
    pub(super) issuer_seal: &'a Value,
    pub(super) keys: &'a dyn KeySource,
    pub(super) clock: &'a dyn EffectiveClock,
}
impl SessionPresenter<'_> {
    /// Exact displayed lineage for the envelope verified under the current owner fence.
    pub(super) fn lineage(&self) -> Result<Value, StoreError> {
        Self::envelope_lineage(self.envelope)
    }
    fn envelope_lineage(envelope: &Value) -> Result<Value, StoreError> {
        let authority = field(envelope, "authority")?;
        let members = field(envelope, "members")?;
        let chain = digest(&obj([
            ("contract", s("writ-delegation-chain/2")),
            ("tenant", field(authority, "tenant")?.clone()),
            ("project", field(authority, "project")?.clone()),
            ("members", members.clone()),
        ]))?;
        let lineage = digest(&obj([
            ("contract", s("writ-grant-lineage/1")),
            ("binding", authority.clone()),
            ("chain", s(chain.as_str())),
        ]))?;
        Ok(obj([
            ("contract", s("writ-approval-lineage/1")),
            ("binding", authority.clone()),
            ("lineage", s(lineage.as_str())),
            ("members", members.clone()),
        ]))
    }
    pub(super) fn audit(&self) -> Result<Value, StoreError> {
        let (head, seal) = self.current.head();
        let id = writ_broker::ingress::Seal::from_value(seal)
            .and_then(|sig| sig.key_id().and_then(KeyId::parse))
            .ok_or_else(invalid)?;
        let now = self.clock.read().map_err(|_| invalid())?.effective;
        let material = match self
            .keys
            .key(writ_broker::keys::KeyPurpose::Ingress, &id, now)
            .map_err(|_| invalid())?
        {
            writ_broker::keys::KeyStatus::Active(m) => m.digest(),
            _ => return Err(invalid()),
        };
        Ok(obj([
            ("lineage", field(&self.lineage()?, "lineage")?.clone()),
            ("issuer_key", s(id.as_str())),
            ("issuer_material", s(material.as_str())),
            ("revision", field(head, "revision")?.clone()),
            ("history", field(head, "history")?.clone()),
            ("head_seal_sha", s(digest(seal)?.as_str())),
            ("host_seal_sha", s(digest(self.host_seal)?.as_str())),
            ("request_seal_sha", s(digest(self.issuer_seal)?.as_str())),
        ]))
    }
    pub(super) fn authenticate(
        &self,
        ledger: &PostgresLedger,
        tx: &mut Transaction<'_>,
        now: Timestamp,
    ) -> Result<VerifiedRequest, StoreError> {
        let prefix = Prefix::load(ledger, tx)?;
        let expected = prefix.head(prefix.events.len(), &prefix.history)?;
        let (current, seal) = self.current.head();
        if current != &expected {
            return Err(invalid());
        }
        let head = prefix.verify(current, seal, self.keys, now)?;
        let connection = self.current.connection();
        if connection.scope != prefix.scope()? {
            return Err(invalid());
        }
        let snapshot = prefix.replay()?;
        let members = field(self.envelope, "members")?;
        let chain_sha = digest(&obj([
            ("contract", s("writ-delegation-chain/2")),
            ("tenant", s(connection.scope.tenant)),
            ("project", s(connection.scope.project)),
            ("members", members.clone()),
        ]))?;
        let crate::session_chain::Delegation::Available(chain) =
            crate::session_chain::verify_delegation(connection, &snapshot, &chain_sha)
        else {
            return Err(invalid());
        };
        if &chain.encoded_members() != members {
            return Err(invalid());
        }
        let realm = text(&prefix.binding, "realm")?;
        let raw = field(self.envelope, "action_request")?;
        let action = writ_broker::writ_kernel::contracts::ActionRequest::from_value(raw)
            .map_err(|_| invalid())?;
        if (
            action.tenant_id.as_str(),
            action.project_id.as_str(),
            action.principal.id.as_str(),
            action.session_id.as_str(),
            action.agent_id.as_deref(),
            action.principal.verified_by.as_str(),
        ) != (
            connection.scope.tenant,
            connection.scope.project,
            connection.principal,
            connection.session.id,
            Some(connection.agent),
            realm,
        ) || action.parent_session_id.as_deref()
            != chain.members().last().and_then(|m| m.parent.map(|v| v.id))
            || self.envelope
                != &obj([
                    (
                        "contract",
                        s(writ_broker::ingress::DELEGATED_ACTION_CONTRACT),
                    ),
                    ("authority", prefix.binding.clone()),
                    ("members", members.clone()),
                    ("principal", obj([("verified_by", s(realm))])),
                    ("session", session_value(connection.session)),
                    ("action_request", raw.clone()),
                ])
        {
            return Err(invalid());
        }
        let mut bindings = IngressBindings::new();
        if !bindings.bind(realm, prefix.host_key.clone()) {
            return Err(invalid());
        }
        let host = verify_ingress_keyed(
            self.envelope,
            Some(self.host_seal),
            self.keys,
            &bindings,
            now,
        )
        .map_err(|_| invalid())?;
        let attestation = obj([
            ("contract", s("writ-delegated-request/1")),
            ("binding", prefix.binding.clone()),
            (
                "principal",
                obj([("verified_by", s(text(&prefix.binding, "issuer")?))]),
            ),
            ("request", s(host.fingerprint().as_str())),
            ("chain", s(chain.fingerprint().as_str())),
        ]);
        let issuer = prefix.verify(&attestation, self.issuer_seal, self.keys, now)?;
        if head.seal_key() != issuer.seal_key()
            || host.seal_key().map(|k| k.1) == issuer.seal_key().map(|k| k.1)
        {
            return Err(invalid());
        }
        let epoch = Some(ledger.epoch);
        let [t, p, s, g, e] = ledger.binding.params(&epoch);
        for verified in [&host, &issuer] {
            let (key, material) = verified.seal_key().ok_or_else(invalid)?;
            let row=tx.query_one("SELECT epoch,seal_current FROM writ_ledger.session_signing_key($1,$2,$3,$4,$5,$6,$7)",&[t,p,s,g,e,&key.as_str(),&material.as_str()]).map_err(decode)?;
            ledger.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            if !row.try_get::<_, bool>("seal_current").map_err(decode)? {
                return Err(invalid());
            }
        }
        Ok(host)
    }
}
use writ_broker::{
    clock::ObservedTime,
    execute::{DelegatedGrantLedger, DispatchIntent, Dispatched},
    grants::{ReserveOutcome, ReserveRequest},
    refusal::Refusal,
    workflow::{DelegatedWorkflowLedger, PromotionIntent, PromotionOutcome, SignoffRequest},
};
impl DelegatedGrantLedger for PostgresLedger {
    type Proof<'a> = SessionPresenter<'a>;
    fn authenticate_delegated(
        &self,
        proof: &SessionPresenter<'_>,
        now: ObservedTime,
    ) -> Result<Result<VerifiedRequest, Refusal>, TxFailure> {
        let mut client = self.client.begin_session(CATEGORY)?;
        write_transaction(&mut client, CATEGORY, |tx| {
            Ok(Finish::Rollback(Ok(proof.authenticate(
                self,
                tx,
                now.at(),
            )?)))
        })
    }
    fn reserve_delegated(
        &self,
        _: &ReserveRequest<'_>,
        _: &SessionPresenter<'_>,
        _: ObservedTime,
    ) -> Result<Result<ReserveOutcome, Refusal>, TxFailure> {
        Ok(Err(Refusal::GrantMismatch))
    }
    fn dispatch_delegated(
        &self,
        _: &DispatchIntent<'_>,
        _: &SessionPresenter<'_>,
        _: ObservedTime,
    ) -> Result<Result<Dispatched, Refusal>, TxFailure> {
        Ok(Err(Refusal::GrantMismatch))
    }
}
impl DelegatedWorkflowLedger for PostgresLedger {
    type Sources<'a> = Option<&'a dyn SessionSource>;
    fn delegated_promotion_receipt(
        &self,
        proof: &SessionPresenter<'_>,
        v: &VerifiedRequest,
        tenant: &str,
        key: &str,
    ) -> Result<Result<Option<(String, PromotionOutcome)>, Refusal>, StoreError> {
        if tenant != self.binding.tenant() {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let mut client = self.client.begin_session(CATEGORY)?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let now = proof.clock.read().map_err(|_| invalid())?.effective;
            let verified = proof.authenticate(self, tx, now)?;
            if verified.fingerprint() != v.fingerprint() {
                return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
            }
            self.verified_receipt_locked(tx, &verified, key)
                .map(Finish::Rollback)
        })
        .map_err(StoreError::from)
    }
    fn record_delegated_sources(
        &self,
        rows: &[SignoffRequest],
        proof: &SessionPresenter<'_>,
        observed: ObservedTime,
    ) -> Result<Result<(), Refusal>, TxFailure> {
        let mut client = self.client.begin_session(CATEGORY)?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let verified = proof.authenticate(self, tx, observed.at())?;
            let leaf = proof.current.connection();
            let realm = text(field(proof.envelope, "authority")?, "realm")?;
            if rows.is_empty()
                || rows.iter().any(|r| {
                    r.request_fingerprint() != verified.fingerprint().as_str()
                        || (r.tenant_id(), r.project_id())
                            != (leaf.scope.tenant, leaf.scope.project)
                        || (
                            r.requester().issuer.as_str(),
                            r.requester().subject.as_str(),
                        ) != (realm, leaf.principal)
                        || r.agent().map(|a| (a.issuer.as_str(), a.subject.as_str()))
                            != Some((realm, leaf.agent))
                })
            {
                return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
            }
            let body = json::canonical(proof.envelope).map_err(|_| invalid())?;
            let evidence = json::canonical(&obj([
                ("envelope", s(&body)),
                ("delegation", proof.audit()?),
                ("source", proof.signoff_document()?),
            ]))
            .map_err(|_| invalid())?;
            self.record_signoff_rows(tx, rows, Some(&evidence))?;
            let now = proof.clock.read().map_err(|_| invalid())?.effective;
            if now < observed.at() || proof.authenticate(self, tx, now)? != verified {
                return Err(invalid());
            }
            Ok(Finish::Commit(Ok(())))
        })
    }

    fn promote_with_sources(
        &self,
        intent: &PromotionIntent<'_>,
        presenter: Option<&SessionPresenter<'_>>,
        sources: &Option<&dyn SessionSource>,
    ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure> {
        let group = match signoff::witnesses(*sources, &intent.signoff_ids()) {
            Ok(g) => g,
            Err(reason) => return Ok(Err(reason)),
        };
        self.commit_presented_promotion(intent, presenter, &group)
    }
}

impl PostgresLedger {
    pub(super) fn session_approval(
        &self,
        proof: &SessionPresenter<'_>,
        policy: &writ_broker::policy::SharedPolicy<'_>,
        now: ObservedTime,
    ) -> Result<writ_broker::approval::ApprovalRequest, TxFailure> {
        let epoch = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&epoch);
        let mut client = self.client.begin_session(CATEGORY)?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let authenticated = proof.authenticate(self, tx, now.at())?;
            let raw = field(proof.envelope, "action_request")?;
            if raw
                .get("action")
                .and_then(|a| a.get("kind"))
                .and_then(Value::as_str)
                != Some("workflow.transition")
            {
                return Err(invalid());
            }
            let workflow = writ_broker::execute::execution_workflow(raw)
                .map_err(|_| invalid())?
                .ok_or_else(invalid)?;
            let head = self
                .read_workflow_locked(tx, &workflow)?
                .ok_or_else(invalid)?;
            let revision = writ_broker::writ_kernel::contracts::StateRevision::new(head.revision)
                .ok_or_else(invalid)?;
            let lineage = proof.lineage()?;
            let proposed = writ_broker::approval_store::delegated_approval_request(
                &authenticated,
                &policy.trusted_inputs(revision),
                now,
                &lineage,
            )
            .ok_or_else(invalid)?;
            let canonical = |v: &Value| json::canonical(v).map_err(|_| invalid());
            let (key, material) = authenticated.seal_key().ok_or_else(invalid)?;
            let row=tx.query_one("SELECT * FROM writ_ledger.record_session_approval($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
                &[t,p,s,g,e,&key.as_str(),&material.as_str(),&canonical(proof.envelope)?,&canonical(&proof.audit()?)?,
                &canonical(proposed.context())?,&digest(proof.host_seal)?.as_str()]).map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            let mut fields = proposed.fields().clone();
            fields.request_id = text(proposed.context(), "kernel_reference")?.into();
            fields.created_at =
                Timestamp::parse_rfc3339(row.try_get("created_at").map_err(decode)?)
                    .ok_or_else(invalid)?;
            fields.expires_at =
                Timestamp::parse_rfc3339(row.try_get("expires_at").map_err(decode)?)
                    .ok_or_else(invalid)?;
            let stored = writ_broker::approval::ApprovalRequest::new(fields)
                .and_then(|r| r.with_session_lineage(&lineage))
                .map_err(|_| invalid())?;
            if canonical(stored.context())? != row.try_get::<_, &str>("context").map_err(decode)? {
                return Err(invalid());
            }
            Ok(Finish::Commit(stored))
        })
    }
}
