//! Shared harness pieces: JSON helpers, the injected clock, the storage-boundary fault
//! wrapper around the production ledger, test authorities, the per-case world and the
//! I-1 adaptation labels.

use std::cell::Cell;
use std::collections::BTreeSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use rusqlite::{Connection, OpenFlags};
use writ_broker::approval::ApprovalRequest;
use writ_broker::approval_store::{
    ApprovalLedger, BootstrapEnrollment, CeremonyBegin, CeremonyFinish, CeremonyOutcome,
    IssuedChallenge, OperatorSession, RegistrationBegin, RegistrationFinish, RegistrationLedger,
    RequestRecorded,
};
use writ_broker::clock::{ClockError, ClockEvent, Drift, EffectiveClock, ObservedTime, Reading};
use writ_broker::execute::{
    Broker, DispatchIntent, Dispatched, FailureRecord, Observation, PendingReceipt, Reconciled,
    Resolution,
};
use writ_broker::grants::{GrantInsert, NewGrant, ReserveOutcome, ReserveRequest};
use writ_broker::human::{
    ActiveCredentials, ApprovalChannel, CeremonyStart, CeremonyState, HumanVerifier,
    RegistrationBinding, RegistrationStart, RegistrationVerifier, RelyingParty, SubjectId,
    VerifiedAssertion, VerifiedRegistration, VerifierCapability, VerifierError, ES256,
    WEBAUTHN_PASSKEY,
};
use writ_broker::keys::{MemoryKeyRing, PermitKey};
use writ_broker::policy::{ActivePolicy, ExclusiveHold, PolicyState};
use writ_broker::refusal::Refusal;
use writ_broker::store::{
    ExecuteLedger, GrantLedger, LedgerStore, StoreError, Timestamp, TxFailure, TxStage,
};
use writ_broker::workflow::{
    AdminChange, AdminOperation, AdminPresentation, AdminRefusal, AuthorizedOperator,
    PromotionIntent, PromotionOutcome, SignoffRequest, StoredWorkflow, WorkflowAuthority,
    WorkflowKey, WorkflowLedger,
};
use writ_broker::writ_kernel::json::{self, Digest, Value};
use writ_ledger_sqlite::{BootstrapSession, SqliteEffectStore, SqliteLedger};

/// Test-only administrative channel and credential.
pub const ADMIN_CHANNEL: &str = "m3-closure-admin";
pub const ADMIN_OPERATOR: &str = "operator:m3-closure";
pub const ADMIN_CREDENTIAL: &[u8] = b"m3-closure-test-operator";
pub const TEST_ISSUER: &str = "m3-closure-test-authority";

static CASE_COUNTER: AtomicU64 = AtomicU64::new(0);

// ---------------------------------------------------------------------------
// I-1 adaptation labels (closed vocabulary)

pub const C1: &str = "C1-ingress-audit";
pub const C2: &str = "C2-approval-sealing";
pub const C3: &str = "C3-synthetic-human-authority";
pub const C4: &str = "C4-partial-transaction-unavailability";
pub const C5: &str = "C5-injected-crash-reopen";
pub const C6: &str = "C6-controlled-effect-failure";
pub const C7: &str = "C7-protocol-unknown-op";
pub const C8: &str = "C8-protocol-input-validation";
pub const SEEDED: &str = "seeded-preconditions";
pub const HARNESS_BUNDLE: &str = "harness-authorization-bundle";
pub const TEST_EVIDENCE: &str = "test-authenticated-evidence";
pub const SEALED_EFFECT: &str = "sealed-execute-effect";
pub const DIFFERENCE: &str = "production-difference";
pub const PERMIT_DROPPED: &str = "client-permit-dropped";
pub const ADAPTER_SEALED: &str = "adapter-sealed";

/// The adaptations one case actually exercised.
#[derive(Default)]
pub struct Labels(Mutex<BTreeSet<&'static str>>);

impl Labels {
    pub fn add(&self, label: &'static str) {
        if let Ok(mut set) = self.0.lock() {
            set.insert(label);
        }
    }

    pub fn list(&self) -> Vec<&'static str> {
        self.0
            .lock()
            .map(|s| s.iter().copied().collect())
            .unwrap_or_default()
    }
}

// ---------------------------------------------------------------------------
// JSON helpers

pub fn text(v: &Value, key: &str) -> Option<String> {
    v.get(key).and_then(Value::as_str).map(str::to_string)
}

pub fn refused(code: &str) -> Value {
    json::obj([("code", json::s(code)), ("result", json::s("refused"))])
}

pub fn result(r: &str) -> Value {
    json::obj([("result", json::s(r))])
}

pub fn int(n: u64) -> Value {
    Value::Int(i64::try_from(n).unwrap_or(i64::MAX))
}

pub fn malformed() -> Value {
    json::obj([("input_error", json::s("INPUT_MALFORMED"))])
}

pub fn adapter_error(detail: &str) -> Value {
    json::obj([("adapter_error", json::s(detail))])
}

/// The answer for an M1 operation that has no production counterpart (D-037 item 5):
/// never a canned pass; `extra` carries what production actually did instead, if anything.
pub fn production_difference(reason: &str, extra: Vec<(&str, Value)>) -> Value {
    let mut m = json::Map::new();
    m.insert("reason".into(), json::s(reason));
    m.insert("result".into(), json::s("production_difference"));
    for (k, v) in extra {
        m.insert(k.to_string(), v);
    }
    Value::Obj(m)
}

/// The structured answer for a step the production API cannot express.
pub fn unsupported(
    step: Option<usize>,
    op: &str,
    reason: &str,
    detail: &str,
    steps: Vec<Value>,
) -> Value {
    let step = step.map_or(Value::Null, |i| int(i as u64));
    json::obj([
        (
            "unsupported",
            json::obj([
                ("detail", json::s(detail)),
                ("op", json::s(op)),
                ("reason", json::s(reason)),
                ("step", step),
            ]),
        ),
        ("steps", Value::Arr(steps)),
    ])
}

pub fn refused_setup(case: &str, reason: &str) -> Value {
    json::obj([(
        "refused_setup",
        json::obj([("case", json::s(case)), ("reason", json::s(reason))]),
    )])
}

pub fn unhex(s: &str) -> Option<Vec<u8>> {
    if !s.len().is_multiple_of(2) {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| s.get(i..i + 2).and_then(|b| u8::from_str_radix(b, 16).ok()))
        .collect()
}

/// `v` with the member at `path` set to `value` (a non-object on the path is kept).
pub fn with(v: &Value, path: &[&str], value: Value) -> Value {
    match (v, path) {
        (_, []) => value,
        (Value::Obj(m), [k, rest @ ..]) => {
            let mut m = m.clone();
            let inner = m.get(*k).cloned().unwrap_or(Value::Null);
            m.insert((*k).to_string(), with(&inner, rest, value));
            Value::Obj(m)
        }
        _ => v.clone(),
    }
}

// ---------------------------------------------------------------------------
// Trusted time (injected test clock)

pub struct TestClock(Mutex<Timestamp>);

impl TestClock {
    pub fn set(&self, at: Timestamp) {
        if let Ok(mut now) = self.0.lock() {
            *now = at;
        }
    }
}

impl EffectiveClock for TestClock {
    fn read(&self) -> Result<Reading, ClockError> {
        let now = *self.0.lock().map_err(|_| ClockError::Source)?;
        Ok(Reading {
            effective: now,
            wall: None,
            drift: Drift::Normal,
            drift_changed: false,
        })
    }
}

// ---------------------------------------------------------------------------
// The production ledger behind a test-only storage-boundary fault wrapper (C4, C5)

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Point {
    Reserve,
    Dispatch,
    Observe,
    Promote,
}

/// A storage fault for one lifecycle transaction of the calling thread only (generated
/// `concurrent_faults` groups; never used by a frozen fixture). It fires at most once.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StorageFault {
    /// The transaction cannot begin (C4 for this operation only).
    Unavailable(Point),
    /// `COMMIT` issued and reported failed; nothing was committed (outcome unknown to the broker).
    CommitLost(Point),
    /// `COMMIT` issued and reported failed although it committed (outcome unknown to the broker).
    CommitUnknown(Point),
}

impl StorageFault {
    pub fn parse(name: &str) -> Option<StorageFault> {
        let (tx, kind) = name.split_once('_')?;
        let point = match tx {
            "reserve" => Point::Reserve,
            "dispatch" => Point::Dispatch,
            "observe" => Point::Observe,
            _ => return None,
        };
        match kind {
            "unavailable" => Some(StorageFault::Unavailable(point)),
            "commit_lost" => Some(StorageFault::CommitLost(point)),
            "commit_unknown" => Some(StorageFault::CommitUnknown(point)),
            _ => None,
        }
    }
}

thread_local! {
    static STORAGE_FAULT: Cell<Option<StorageFault>> = const { Cell::new(None) };
}

/// Run `f` with `fault` armed for the calling thread; disarmed afterwards.
pub fn with_storage_fault<T>(fault: Option<StorageFault>, f: impl FnOnce() -> T) -> T {
    STORAGE_FAULT.with(|c| c.set(fault));
    let out = f();
    STORAGE_FAULT.with(|c| c.set(None));
    out
}

/// Take the calling thread's fault if `want` selects it.
fn take_fault(want: impl Fn(StorageFault) -> bool) -> Option<StorageFault> {
    STORAGE_FAULT.with(|c| match c.get() {
        Some(f) if want(f) => {
            c.set(None);
            Some(f)
        }
        _ => None,
    })
}

pub struct Ledger {
    inner: SqliteLedger,
    armed: Mutex<Option<Point>>,
    dead: AtomicBool,
    /// Dependency status (M1 BROKER.md: configuration outside the broker process): shared
    /// with the case, so it survives `restart_broker` until `set_dependency ledger up`.
    pub down: Arc<AtomicBool>,
    labels: Arc<Labels>,
}

fn store_down(name: &str) -> StoreError {
    StoreError::Unavailable {
        category: format!("transaction {name}"),
        code: "io".into(),
    }
}

impl Ledger {
    fn new(inner: SqliteLedger, down: Arc<AtomicBool>, labels: Arc<Labels>) -> Ledger {
        Ledger {
            inner,
            armed: Mutex::new(None),
            dead: AtomicBool::new(false),
            down,
            labels,
        }
    }

    pub fn arm(&self, point: Option<Point>) {
        if let Ok(mut armed) = self.armed.lock() {
            *armed = point;
        }
    }

    pub fn crashed(&self) -> bool {
        self.dead.load(Ordering::SeqCst)
    }

    /// The production ledger itself, for the approval-channel ceremonies of the harness
    /// (M4-11 signoffs through a test verifier, `transition.rs`); never for state writes
    /// that bypass production code.
    pub fn sqlite(&self) -> &SqliteLedger {
        &self.inner
    }

    /// Gate a lifecycle transaction `name` at `point`.
    fn gate(&self, name: &str, point: Option<Point>) -> Result<(), TxFailure> {
        let fail = || TxFailure::new(TxStage::Begin, store_down(name));
        if self.crashed() {
            return Err(fail());
        }
        if self.down.load(Ordering::SeqCst) {
            self.labels.add(C4);
            return Err(fail());
        }
        if let (Some(p), Ok(mut armed)) = (point, self.armed.lock()) {
            if *armed == Some(p) {
                *armed = None;
                self.dead.store(true, Ordering::SeqCst);
                self.labels.add(C5);
                return Err(fail());
            }
        }
        if let Some(p) = point {
            match take_fault(
                |f| matches!(f, StorageFault::Unavailable(q) | StorageFault::CommitLost(q) if q == p),
            ) {
                Some(StorageFault::Unavailable(_)) => {
                    self.labels.add(C4);
                    return Err(fail());
                }
                Some(_) => {
                    self.labels.add(C5);
                    return Err(TxFailure::commit_unknown(store_down(name)));
                }
                None => {}
            }
        }
        Ok(())
    }

    /// After the inner transaction at `point` committed: a thread fault
    /// `CommitUnknown(point)` reports the issued commit as failed with an unknown outcome.
    fn settle<T>(
        &self,
        name: &str,
        point: Point,
        r: Result<Result<T, Refusal>, TxFailure>,
    ) -> Result<Result<T, Refusal>, TxFailure> {
        if matches!(r, Ok(Ok(_)))
            && take_fault(|f| f == StorageFault::CommitUnknown(point)).is_some()
        {
            self.labels.add(C5);
            return Err(TxFailure::commit_unknown(store_down(name)));
        }
        r
    }

    /// Gate a write that stays available while the ledger is `down`.
    fn alive(&self, name: &str) -> Result<(), StoreError> {
        if self.crashed() {
            Err(store_down(name))
        } else {
            Ok(())
        }
    }
}

impl GrantLedger for Ledger {
    fn insert_grant(&self, grant: &NewGrant) -> Result<GrantInsert, StoreError> {
        self.gate("approve", None).map_err(|f| f.error)?;
        self.inner.insert_grant(grant)
    }

    fn reserve(
        &self,
        request: &ReserveRequest<'_>,
    ) -> Result<Result<ReserveOutcome, Refusal>, TxFailure> {
        self.gate("reserve", Some(Point::Reserve))?;
        self.settle("reserve", Point::Reserve, self.inner.reserve(request))
    }
}

impl ExecuteLedger for Ledger {
    fn dispatch(
        &self,
        intent: &DispatchIntent<'_>,
    ) -> Result<Result<Dispatched, Refusal>, TxFailure> {
        self.gate("dispatch", Some(Point::Dispatch))?;
        self.settle("dispatch", Point::Dispatch, self.inner.dispatch(intent))
    }

    fn observe_effect(&self, observation: &Observation<'_>) -> Result<(), TxFailure> {
        self.gate("observe", Some(Point::Observe))?;
        let r = self.inner.observe_effect(observation).map(Ok);
        self.settle("observe", Point::Observe, r)
            .map(|r: Result<(), Refusal>| r.unwrap_or(()))
    }

    fn pending_receipts(&self, gate: &ExclusiveHold<'_>) -> Result<Vec<PendingReceipt>, TxFailure> {
        self.gate("reconcile_scan", None)?;
        self.inner.pending_receipts(gate)
    }

    fn reconcile(
        &self,
        gate: &ExclusiveHold<'_>,
        resolutions: &[Resolution],
    ) -> Result<Reconciled, TxFailure> {
        self.gate("reconcile", None)?;
        self.inner.reconcile(gate, resolutions)
    }

    fn record_failure(&self, code: &str, record: &FailureRecord) -> Result<(), StoreError> {
        self.alive("audit")?;
        self.inner.record_failure(code, record)
    }

    fn record_approval_request(
        &self,
        request: &ApprovalRequest,
    ) -> Result<RequestRecorded, TxFailure> {
        self.gate("approval_request", None)?;
        self.inner.record_approval_request(request)
    }
}

/// The approval channel's ceremonies on the production ledger (M4 lifecycle, D-042), gated
/// like every other transaction of the case (crash and `ledger: down`).
impl Ledger {
    pub fn begin_ceremony(
        &self,
        begin: &CeremonyBegin<'_>,
    ) -> Result<Result<IssuedChallenge, Refusal>, TxFailure> {
        self.gate("challenge_issue", None)?;
        self.inner.begin_ceremony(begin)
    }

    pub fn finish_ceremony(
        &self,
        finish: &CeremonyFinish<'_>,
    ) -> Result<Result<CeremonyOutcome, Refusal>, TxFailure> {
        self.gate("ceremony", None)?;
        self.inner.finish_ceremony(finish)
    }

    /// The production ledger itself, for the one-time bootstrap enrollment of the case's
    /// test administrator (an explicit operator call, never an agent or listener path).
    pub fn production(&self) -> &SqliteLedger {
        &self.inner
    }
}

impl WorkflowLedger for Ledger {
    fn workflow(&self, key: &WorkflowKey) -> Result<Option<StoredWorkflow>, StoreError> {
        self.alive("read")?;
        self.inner.workflow(key)
    }

    fn promotion_receipt(
        &self,
        tenant_id: &str,
        idempotency_key: &str,
    ) -> Result<Option<(String, PromotionOutcome)>, StoreError> {
        self.alive("read")?;
        self.inner.promotion_receipt(tenant_id, idempotency_key)
    }

    fn administer(&self, change: &AdminChange) -> Result<Result<(), Refusal>, TxFailure> {
        self.gate("admin", None)?;
        self.inner.administer(change)
    }

    fn promote(
        &self,
        intent: &PromotionIntent<'_>,
    ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure> {
        self.gate("promote", Some(Point::Promote))?;
        self.inner.promote(intent)
    }

    fn record_signoff_requests(&self, requests: &[SignoffRequest]) -> Result<(), TxFailure> {
        self.gate("signoff_request", None)?;
        self.inner.record_signoff_requests(requests)
    }
}

impl LedgerStore for &Ledger {
    fn owner_epoch(&self) -> u64 {
        LedgerStore::owner_epoch(&&self.inner)
    }

    fn record_refusal(&mut self, code: &str) -> Result<(), StoreError> {
        self.alive("audit")?;
        let mut inner: &SqliteLedger = &self.inner;
        inner.record_refusal(code)
    }

    fn record_transition_refusal(
        &mut self,
        refusal: &writ_broker::workflow::TransitionRefusal,
    ) -> Result<(), StoreError> {
        self.alive("audit")?;
        let mut inner = &self.inner;
        inner.record_transition_refusal(refusal)
    }

    fn time_floor(&self) -> Result<Option<Timestamp>, StoreError> {
        self.alive("read")?;
        LedgerStore::time_floor(&&self.inner)
    }

    fn raise_time_floor(&mut self, at: Timestamp) -> Result<Timestamp, StoreError> {
        self.alive("time_floor")?;
        let mut inner: &SqliteLedger = &self.inner;
        inner.raise_time_floor(at)
    }

    fn record_clock_event(&mut self, event: &ClockEvent) -> Result<(), StoreError> {
        self.alive("clock_event")?;
        let mut inner: &SqliteLedger = &self.inner;
        inner.record_clock_event(event)
    }
}

// ---------------------------------------------------------------------------
// Test authorities

/// The issuer of the case's test human subjects (one per fixture channel human).
pub const TEST_SUBJECT_ISSUER: &str = "m3-closure-test-realm";
/// The case's test administrator (bootstrap enrollment; enrolls the fixture humans).
pub const TEST_ADMIN: &str = "m3-closure-admin";
/// The approval listener's channel identity (from configuration, never a submitted field).
pub const LISTENER_CHANNEL: &str = "m3-closure-approval-listener";

/// The credential id enrolled for a test subject.
pub fn test_credential(subject: &str) -> String {
    format!("m3c-cred:{subject}")
}

/// The response the test verifier accepts for the case administrator.
pub const ADMIN_RESPONSE: &str = "m3-closure-admin-assertion";

/// A NON-SHIPPING test verifier (C3, D-042: only in this Cargo example, never in a library
/// or release build): it stands in for the WebAuthn verifier of the approval listener. A
/// fixture approval is presented as the response `<channel> NUL <human> NUL <credential>`,
/// accepted only when the fixture's channel table lists exactly that credential for that
/// human on that channel and the human is the ceremony's subject; the case administrator
/// answers [`ADMIN_RESPONSE`]. Every accepted answer is still checked by the broker against
/// the stored challenge (`VerifiedAssertion::check`), like the real verifier's.
pub struct ChannelVerifier {
    pub channels: Value,
    pub labels: Arc<Labels>,
    pub nonce: AtomicU64,
}

impl HumanVerifier for ChannelVerifier {
    fn relying_party(&self) -> writ_broker::human::RelyingParty {
        writ_broker::human::RelyingParty {
            rp_id: "localhost".into(),
            origin: "http://localhost:8443".into(),
        }
    }

    fn begin(
        &self,
        _subject: &SubjectId,
        _credentials: &ActiveCredentials,
    ) -> Result<CeremonyStart, VerifierError> {
        let state = format!(
            "m3c-ceremony-{}-{}",
            CASE_COUNTER.load(Ordering::SeqCst),
            self.nonce.fetch_add(1, Ordering::SeqCst)
        )
        .into_bytes();
        Ok(CeremonyStart {
            client_options: Vec::new(),
            challenge_digest: Digest::of_bytes(&state),
            state: CeremonyState::from_bytes(state),
        })
    }

    fn finish(
        &self,
        cap: &VerifierCapability,
        state: &CeremonyState,
        response: &[u8],
        credentials: &ActiveCredentials,
    ) -> Result<VerifiedAssertion, VerifierError> {
        let subject = credentials.subject();
        let authenticated = if subject.subject == TEST_ADMIN {
            response == ADMIN_RESPONSE.as_bytes()
        } else {
            let text = std::str::from_utf8(response).map_err(|_| VerifierError::Malformed)?;
            let mut parts = text.split('\0');
            let (Some(channel), Some(human), Some(secret), None) =
                (parts.next(), parts.next(), parts.next(), parts.next())
            else {
                return Err(VerifierError::Malformed);
            };
            let listed = self
                .channels
                .get(channel)
                .and_then(|c| c.get(human))
                .and_then(Value::as_str);
            human == subject.subject && listed == Some(secret)
        };
        if !authenticated {
            return Err(VerifierError::SignatureInvalid);
        }
        let credential = test_credential(&subject.subject);
        if !credentials.ids().contains(&credential) {
            return Err(VerifierError::CredentialUnknown);
        }
        if subject.subject != TEST_ADMIN {
            self.labels.add(C3);
        }
        Ok(VerifiedAssertion::new(
            cap,
            subject.clone(),
            &credential,
            true,
            WEBAUTHN_PASSKEY,
            Digest::of_bytes(state.as_bytes()),
            None,
        ))
    }
}

/// A NON-SHIPPING test registration verifier (C3, D-042; only in this Cargo example): it
/// stands in for the WebAuthn registration of the approval listener. The response is the
/// credential id; the result is ES256 and user verified, and the ledger still accepts it
/// only against its own registration row (S5, X8: raw public material is never enrolled).
pub struct Registrar;

static REGISTRATION_NONCE: AtomicU64 = AtomicU64::new(0);

impl RegistrationVerifier for Registrar {
    fn relying_party(&self) -> RelyingParty {
        RelyingParty {
            rp_id: "localhost".into(),
            origin: "http://localhost:8443".into(),
        }
    }

    fn begin_registration(&self, _subject: &SubjectId) -> Result<RegistrationStart, VerifierError> {
        let state = format!(
            "m3c-registration-{}-{}",
            CASE_COUNTER.load(Ordering::SeqCst),
            REGISTRATION_NONCE.fetch_add(1, Ordering::SeqCst)
        )
        .into_bytes();
        Ok(RegistrationStart {
            client_options: Vec::new(),
            state: CeremonyState::from_bytes(state),
        })
    }

    fn finish_registration(
        &self,
        cap: &VerifierCapability,
        binding: &RegistrationBinding,
        _state: &CeremonyState,
        response: &[u8],
    ) -> Result<VerifiedRegistration, VerifierError> {
        let credential = std::str::from_utf8(response).map_err(|_| VerifierError::Malformed)?;
        Ok(VerifiedRegistration::new(
            cap,
            binding,
            credential,
            b"m3c-test-public-material".to_vec(),
            ES256,
            true,
        ))
    }
}

/// The operator page-session id of the adapter's enrollments (D-043 Y2).
pub const OPERATOR_SESSION: &str = "m3c-operator-session";

/// `operator`'s adapter page session ([`OPERATOR_SESSION`]).
pub fn operator_session(operator: &SubjectId) -> OperatorSession {
    OperatorSession {
        operator: operator.clone(),
        session_id: OPERATOR_SESSION.into(),
    }
}

/// An operator starting a registration on the serving ledger (D-043 Y2): the ledger, the
/// operator's page session and the operator's test assertion response.
pub type Starter<'a> = (&'a SqliteLedger, &'a OperatorSession, &'a str);

/// A test credential `credential` for `who` from `ledger`'s registration ceremony: the
/// bootstrap session's own row, or (with `operator`) a row created by that operator's
/// authenticated `RegistrationStart` ceremony in its session (D-043 Y2).
pub fn register(
    ledger: &dyn RegistrationLedger,
    now: &dyn Fn() -> Result<ObservedTime, String>,
    who: &SubjectId,
    credential: &str,
    operator: Option<Starter<'_>>,
) -> Result<VerifiedRegistration, String> {
    let issued = match operator {
        Some((serving, o, response)) => {
            let op = writ_broker::approval_store::CeremonyOp::RegistrationStart {
                subject: who.clone(),
                operator: o.operator.clone(),
                operator_session: o.session_id.clone(),
            };
            let key = format!("m3c-start-{}", who.subject);
            let c = serving
                .begin_ceremony(&CeremonyBegin {
                    op: &op,
                    subject: &o.operator,
                    idempotency_key: &key,
                    now: now()?,
                })
                .map_err(|f| format!("registration start: {}", f.error))?
                .map_err(|r| format!("registration start refused: {}", r.code()))?;
            let done = serving
                .finish_ceremony(&CeremonyFinish {
                    op: &op,
                    challenge_id: &c.challenge_id,
                    response: response.as_bytes(),
                    idempotency_key: &key,
                    now: now()?,
                })
                .map_err(|f| format!("registration start: {}", f.error))?
                .map_err(|r| format!("registration start refused: {}", r.code()))?;
            match done.result {
                writ_broker::approval_store::CeremonyResult::RegistrationStarted {
                    registration,
                } => registration,
                _ => return Err("registration start: unexpected result".into()),
            }
        }
        None => ledger
            .begin_registration(&RegistrationBegin {
                subject: who,
                operator: None,
                now: now()?,
            })
            .map_err(|f| format!("registration: {}", f.error))?
            .map_err(|r| format!("registration refused: {}", r.code()))?,
    };
    let operator = operator.map(|(_, o, _)| o);
    ledger
        .finish_registration(&RegistrationFinish {
            registration_id: &issued.registration_id,
            response: credential.as_bytes(),
            operator,
            now: now()?,
        })
        .map_err(|f| format!("registration: {}", f.error))?
        .map_err(|r| format!("registration refused: {}", r.code()))
}

/// The case's test administrator `admin` with test credential `credential`, bootstrapped
/// through the production bootstrap entry point on the closed ledger at `path` (S5, X8:
/// exclusive ownership, its own registration row).
fn bootstrap(
    path: &std::path::Path,
    clock: &dyn EffectiveClock,
    admin: &SubjectId,
    credential: &str,
    channel: &ApprovalChannel,
) -> Result<(), String> {
    let session = BootstrapSession::open(path)
        .map_err(|e| format!("bootstrap: {e}"))?
        .map_err(|r| format!("bootstrap refused: {}", r.code()))?
        .with_approval_channel(channel.clone())
        .map_err(|e| format!("bootstrap channel: {e}"))?;
    let now = || {
        session
            .observe(clock)
            .map_err(|e| format!("bootstrap time: {e:?}"))
    };
    let reg = register(&session, &now, admin, credential, None)?;
    let at = now()?;
    session
        .bootstrap(
            &BootstrapEnrollment {
                subject: admin.clone(),
                credential: reg,
                linked_identities: Vec::new(),
            },
            at,
        )
        .map_err(|f| format!("bootstrap: {}", f.error))?
        .map_err(|r| format!("bootstrap refused: {}", r.code()))?;
    Ok(())
}

pub struct TestOperators;

impl WorkflowAuthority for TestOperators {
    fn authorize(
        &self,
        p: &AdminPresentation<'_>,
        _operation: AdminOperation,
        _tenant_id: &str,
        _project_id: &str,
    ) -> Result<AuthorizedOperator, AdminRefusal> {
        if p.channel != ADMIN_CHANNEL
            || p.operator != ADMIN_OPERATOR
            || p.credential != ADMIN_CREDENTIAL
        {
            return Err(AdminRefusal::Unauthenticated);
        }
        Ok(AuthorizedOperator {
            id: ADMIN_OPERATOR.to_string(),
            issuer: TEST_ISSUER.to_string(),
            channel: ADMIN_CHANNEL.to_string(),
            evidence_ref: "test-operator-authentication".to_string(),
        })
    }
}

pub const ADMIN: AdminPresentation<'static> = AdminPresentation {
    channel: ADMIN_CHANNEL,
    operator: ADMIN_OPERATOR,
    credential: ADMIN_CREDENTIAL,
};

// ---------------------------------------------------------------------------
// One case: production ledger, effect store and broker inputs

pub struct Stores {
    pub ledger: Ledger,
    pub effects: SqliteEffectStore,
}

pub struct World {
    pub dir: PathBuf,
    stores: Option<Stores>,
    pub active: ActivePolicy,
    pub clock: TestClock,
    permit_key: PermitKey,
    pub ring: MemoryKeyRing,
    pub labels: Arc<Labels>,
    /// Injected `ledger: down` status, kept across close and reopen (restart).
    pub ledger_down: Arc<AtomicBool>,
    /// The approval channel configured on every open of the ledger (M1).
    channel: ApprovalChannel,
}

pub type ProdBroker<'a> = Broker<'a, Ledger, SqliteEffectStore>;

impl World {
    pub fn create(
        policy: PolicyState,
        now: Timestamp,
        permit_key: PermitKey,
        ring: MemoryKeyRing,
        labels: Arc<Labels>,
        admin: (&SubjectId, &str),
        channel: ApprovalChannel,
    ) -> Result<World, String> {
        let n = CASE_COUNTER.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("writ-m3-closure-{}-{n}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).map_err(|_| "case directory".to_string())?;
        let clock = TestClock(Mutex::new(now));
        drop(
            SqliteLedger::create(&dir.join("ledger.db"))
                .map_err(|e| format!("ledger create: {e}"))?,
        );
        bootstrap(&dir.join("ledger.db"), &clock, admin.0, admin.1, &channel)?;
        let ledger =
            SqliteLedger::open(&dir.join("ledger.db")).map_err(|e| format!("ledger open: {e}"))?;
        let ledger = ledger
            .with_approval_channel(channel.clone())
            .map_err(|e| format!("ledger channel: {e}"))?;
        let effects = SqliteEffectStore::create(&dir.join("effects.db"), ledger.ledger_id())
            .map_err(|e| format!("effects create: {e}"))?;
        let ledger_down = Arc::new(AtomicBool::new(false));
        Ok(World {
            dir,
            stores: Some(Stores {
                ledger: Ledger::new(ledger, ledger_down.clone(), labels.clone()),
                effects,
            }),
            active: ActivePolicy::new(policy),
            clock,
            permit_key,
            ring,
            labels,
            ledger_down,
            channel,
        })
    }

    pub fn stores(&self) -> Result<&Stores, String> {
        self.stores
            .as_ref()
            .ok_or_else(|| "stores closed".to_string())
    }

    pub fn broker(&self) -> Result<ProdBroker<'_>, String> {
        let s = self.stores()?;
        Ok(Broker::new(
            &self.active,
            &self.clock,
            &s.ledger,
            &s.effects,
            &self.permit_key,
        ))
    }

    /// Close the ledger and effect store (no owner remains).
    pub fn close(&mut self) {
        self.stores = None;
    }

    /// Open the closed ledger and effect store with the production `open` (D-020 restart).
    pub fn reopen(&mut self) -> Result<(), String> {
        self.stores = None;
        let ledger = SqliteLedger::open(&self.dir.join("ledger.db"))
            .map_err(|e| format!("ledger reopen: {e}"))?
            .with_approval_channel(self.channel.clone())
            .map_err(|e| format!("ledger channel: {e}"))?;
        let effects = SqliteEffectStore::open(&self.dir.join("effects.db"), ledger.ledger_id())
            .map_err(|e| format!("effects reopen: {e}"))?;
        self.stores = Some(Stores {
            ledger: Ledger::new(ledger, self.ledger_down.clone(), self.labels.clone()),
            effects,
        });
        Ok(())
    }

    pub fn audit(&self, code: &str) {
        if let Ok(s) = self.stores() {
            let mut l: &Ledger = &s.ledger;
            let _ = l.record_refusal(code);
        }
    }

    /// A read-only connection for inspection, only while every store is closed
    /// (quiescent; never while a broker owns the ledger, D-037 item 7).
    pub fn reader(&self, file: &str) -> Result<Connection, String> {
        if self.stores.is_some() {
            return Err("inspection refused while the stores are open".into());
        }
        Connection::open_with_flags(self.dir.join(file), OpenFlags::SQLITE_OPEN_READ_ONLY)
            .map_err(|e| format!("read {file}: {e}"))
    }

    /// A read-write connection for the test seeder, only while every store is closed.
    pub fn seeder(&self) -> Result<Connection, String> {
        if self.stores.is_some() {
            return Err("seeding refused while the stores are open".into());
        }
        Connection::open_with_flags(
            self.dir.join("ledger.db"),
            OpenFlags::SQLITE_OPEN_READ_WRITE,
        )
        .map_err(|e| format!("seed ledger: {e}"))
    }
}

impl Drop for World {
    fn drop(&mut self) {
        self.stores = None;
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

pub fn count(c: &Connection, sql: &str) -> Result<u64, String> {
    c.query_row(sql, [], |r| r.get::<_, i64>(0))
        .map(|n| u64::try_from(n).unwrap_or(0))
        .map_err(|e| format!("{sql}: {e}"))
}

pub fn pairs(c: &Connection, sql: &str) -> Result<Vec<(String, i64)>, String> {
    let mut st = c.prepare(sql).map_err(|e| format!("{sql}: {e}"))?;
    let rows = st
        .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))
        .map_err(|e| format!("{sql}: {e}"))?;
    rows.collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("{sql}: {e}"))
}

pub fn strings(c: &Connection, sql: &str) -> Result<Vec<String>, String> {
    let mut st = c.prepare(sql).map_err(|e| format!("{sql}: {e}"))?;
    let rows = st
        .query_map([], |r| r.get::<_, String>(0))
        .map_err(|e| format!("{sql}: {e}"))?;
    rows.collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("{sql}: {e}"))
}
