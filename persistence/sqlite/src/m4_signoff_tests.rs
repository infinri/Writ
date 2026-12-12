//! M4-06 signoff tests on the SQLite ledger and the production broker (D-040 O-4, O-5, O-7;
//! D-042 item 2; M4-INTERFACES I-5, I-8, X6, X7): signoff exclusions read from authoritative
//! ledger state (stored promotion contexts, enrollment links, administrative changers) and
//! fingerprinted with the displayed context; caller input only adds; the use-time checks of
//! `check_use` inside the promotion transaction; atomic single-use consumption with the
//! promotion; identical retries replay their receipt; and the exact ledger order of
//! concurrent revocation (signoff, credential, subject, role) against promotion consumption
//! (M4-12, CO-PROP-02). Ceremonies run through a test verifier (test code only;
//! `VerifierCapability` is allowed here); the records, attestations and keys are test
//! evidence.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Barrier};
use std::thread;

use writ_broker::acceptance::{MAC_ALG, RECORD_CONTRACT, RECORD_CONTRACT_V2, RECORD_PURPOSE};
use writ_broker::approval::{ApprovalCode, ChallengeRefusal, NewSignoff, RevocationTarget};
use writ_broker::approval_store::{
    ApprovalLedger, CeremonyBegin, CeremonyFinish, CeremonyOp, CeremonyOutcome, CeremonyResult,
    IssuedChallenge, NewEnrollment, NewRole, SignoffParties, UseState,
};
use writ_broker::clock::{observe, ObservedTime};
use writ_broker::execute::Broker;
use writ_broker::human::{
    ActiveCredentials, ApprovalChannel, CeremonyStart, CeremonyState, HumanVerifier, Permission,
    PrincipalKind, SubjectId, VerifiedAssertion, VerifierCapability, VerifierError,
    WEBAUTHN_PASSKEY,
};
use writ_broker::keys::{AcceptanceRecordKey, MemoryKeys, PermitKey, RunnerAttestationKey};
use writ_broker::policy::{ActivePolicy, PolicyState};
use writ_broker::refusal::Refusal;
use writ_broker::workflow::{AdminRequest, PromotionOutcome, Trust};
use writ_broker::writ_kernel::json::{self, Digest, Value};
use writ_broker::writ_kernel::policy::{load_bundle, LoadedBundle};
use writ_broker::writ_kernel::time::Timestamp;

use super::grant_tests::{set, verify, TestClock};
use super::m4_support::{
    bootstrap_root_at, enroll_op, registered, TestVerifier as RegistrationFixture,
};
use super::transition_tests::{
    alice, committed, parse, sha, sign, transition, wf, Docs, Operators, Snapshots, RECORD_KEY,
};
use super::{SqliteEffectStore, SqliteLedger};

const T: &str = "fixture-tenant";
const P: &str = "fixture-project";
const ADAPTER: &str = "writ-host-adapter:fixture";
const RUNNER_KEY: [u8; 32] = [0x6b; 32];

fn now() -> Timestamp {
    Timestamp::parse_strict("2026-11-07T11:00:00Z").unwrap()
}

// ---------------------------------------------------------------------------
// Test verifier (test code only): responses are `ok:<credential id>`; anything else is a
// forged signature.

#[derive(Default)]
struct TestVerifier {
    next: AtomicU64,
}

impl HumanVerifier for TestVerifier {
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
        let n = self.next.fetch_add(1, Ordering::SeqCst);
        let state = format!("signoff-nonce-{n}").into_bytes();
        Ok(CeremonyStart {
            client_options: b"options".to_vec(),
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
        let text = std::str::from_utf8(response).map_err(|_| VerifierError::Malformed)?;
        let (mode, credential) = text.split_once(':').ok_or(VerifierError::Malformed)?;
        if !credentials.ids().iter().any(|c| c == credential) {
            return Err(VerifierError::CredentialUnknown);
        }
        if mode != "ok" {
            return Err(VerifierError::SignatureInvalid);
        }
        Ok(VerifiedAssertion::new(
            cap,
            credentials.subject().clone(),
            credential,
            true,
            WEBAUTHN_PASSKEY,
            Digest::of_bytes(state.as_bytes()),
            None,
        ))
    }
}

// ---------------------------------------------------------------------------
// Trusted test documents: a requirement set with the human criterion `signoff`.

fn requirements() -> Value {
    parse(&format!(
        r#"{{"acceptance_policy_id":"accept-code-review","acceptance_policy_version":"3","acceptance_policy_bundle_sha":"{}","criteria":[{{"criterion_id":"build","required_class":"mechanical"}},{{"criterion_id":"docs","required_class":"evidence"}},{{"criterion_id":"signoff","required_class":"human"}}]}}"#,
        sha('c')
    ))
}

/// The fixture bundle plus an unprotected `accepted` to `verifying` reopening.
fn bundle() -> LoadedBundle {
    let mut b = parse(include_str!(
        "../../../m1/fixtures/transition/m1-transition.bundle.json"
    ));
    let mut statements = b.get("statements").unwrap().as_arr().unwrap().to_vec();
    statements.push(parse(
        r#"{"statement_id":"permit-reopen","effect":"permit","action_kinds":["workflow.transition"],"resource_prefixes":["workflow:fixture-tenant/fixture-project/"],"from_states":["accepted"],"to_states":["verifying"],"reason_code":"REOPEN_PERMITTED"}"#,
    ));
    b = set(&b, &["statements"], Value::Arr(statements));
    load_bundle(&b).unwrap()
}

/// Authenticated record `id` (verifying to accepted at `revision`) with the human criterion;
/// `/2` naming `signoff` for it, or `/1` when `signoff` is `None`.
fn record(id: &str, revision: i64, att: &str, signoff: Option<&str>) -> Value {
    let mut r = parse(&format!(
        r#"{{"contract_version":"m1-draft-3","acceptance_record_id":"{id}","tenant_id":"{T}","project_id":"{P}","task_id":"task-1","workflow_id":"wf-1","transition":{{"from_state":"verifying","to_state":"accepted"}},"artifact_snapshot_id":"snap-1","artifact_digest":"{}","acceptance_policy_id":"accept-code-review","acceptance_policy_version":"3","acceptance_policy_bundle_sha":"{}","state_revision":{revision},"status":"accepted","issued_at":"2026-11-07T10:00:00Z","expires_at":"2026-11-07T12:00:00Z","criteria":[{{"criterion_id":"build","mandatory":true,"required_class":"mechanical","status":"pass","evaluator_id":"ci-runner","evaluator_trust":"M","fresh_until":"2026-11-07T11:30:00Z"}},{{"criterion_id":"docs","mandatory":true,"required_class":"evidence","status":"pass","evaluator_id":"doc-check","evaluator_trust":"E","fresh_until":"2026-11-07T11:30:00Z"}},{{"criterion_id":"signoff","mandatory":true,"required_class":"human","status":"pass","evaluator_id":"approval-service","evaluator_trust":"H","fresh_until":"2026-11-07T11:30:00Z"}}],"record_digest":"{}"}}"#,
        sha('b'),
        sha('c'),
        sha('0')
    ));
    let d = json::digest(&r.without("record_digest")).unwrap();
    r = set(&r, &["record_digest"], json::s(d.as_str()));
    let v2 = signoff.is_some();
    let eval = |criterion: &str, evaluator: &str, attestation: Value, so: Value| {
        let mut e = json::obj([
            ("attestation_id", attestation),
            ("criterion_id", json::s(criterion)),
            ("environment_digest", json::s(&sha('2'))),
            ("evaluation_id", json::s(&format!("eval-{criterion}"))),
            ("evaluator_id", json::s(evaluator)),
            ("evaluator_version", json::s("1.4.0")),
            ("evidence_digests", Value::Arr(vec![])),
            ("implementation_digest", json::s(&sha('1'))),
            ("registry_revision", Value::Int(12)),
        ]);
        if v2 {
            e = set(&e, &["signoff_id"], so);
        }
        e
    };
    let doc = json::obj([
        (
            "auth",
            json::obj([
                ("alg", json::s(MAC_ALG)),
                ("key_id", json::s("acc-key-1")),
                ("mac", json::s(&"0".repeat(64))),
            ]),
        ),
        (
            "contract_version",
            json::s(if v2 {
                RECORD_CONTRACT_V2
            } else {
                RECORD_CONTRACT
            }),
        ),
        (
            "evaluations",
            Value::Arr(vec![
                eval("build", "ci-runner", json::s(att), Value::Null),
                eval("docs", "doc-check", Value::Null, Value::Null),
                eval(
                    "signoff",
                    "approval-service",
                    Value::Null,
                    signoff.map_or(Value::Null, json::s),
                ),
            ]),
        ),
        ("issuer", json::s("acceptance-service")),
        ("mode", json::s("governed")),
        ("purpose", json::s(RECORD_PURPOSE)),
        ("record", r),
    ]);
    sign(&doc, &RECORD_KEY)
}

fn attestation(id: &str, record_id: &str, revision: i64) -> Value {
    let mut a = parse(include_str!(
        "../../../docs/contracts/proposed/examples/runner-attestation.valid.json"
    ));
    for (k, v) in [
        ("attestation_id", json::s(id)),
        ("tenant_id", json::s(T)),
        ("project_id", json::s(P)),
        (
            "canonical_target",
            json::s(&format!("workflow:{T}/{P}/wf-1")),
        ),
        ("acceptance_record_id", json::s(record_id)),
        ("state_revision", Value::Int(revision)),
    ] {
        a = set(&a, &[k], v);
    }
    sign(&a, &RUNNER_KEY)
}

fn registry_entry(evaluator: &str) -> Value {
    let mut v = parse(include_str!(
        "../../../docs/contracts/proposed/examples/evaluator-registry-entry.valid.json"
    ));
    v = set(&v, &["scope", "tenant_id"], json::s(T));
    v = set(&v, &["scope", "project_id"], json::s(P));
    let (class, trust, criterion) = match evaluator {
        "doc-check" => ("evidence", "E", "docs"),
        "approval-service" => ("human", "H", "signoff"),
        _ => return v,
    };
    v = set(&v, &["evaluator_id"], json::s(evaluator));
    v = set(&v, &["class"], json::s(class));
    v = set(&v, &["trust"], json::s(trust));
    v = set(&v, &["criteria"], Value::Arr(vec![json::s(criterion)]));
    if let Value::Obj(m) = &mut v {
        m.remove("command");
    }
    v
}

/// verifying to accepted at `expected`, bound to record `id`, as `principal`.
fn accept_as(key: &str, expected: i64, id: &str, principal: &str) -> Value {
    let r = transition(
        key,
        "verifying",
        "accepted",
        expected,
        Some((id, "snap-1", &sha('b'))),
    );
    set(&r, &["principal", "id"], json::s(principal))
}

fn accept(key: &str, expected: i64, id: &str) -> Value {
    accept_as(key, expected, id, "agent:session-1")
}

fn human(s: &str) -> SubjectId {
    SubjectId::new("writ-local", s)
}

fn requester() -> SubjectId {
    SubjectId::new(ADAPTER, "agent:session-1")
}

fn ap(code: ApprovalCode) -> Refusal {
    Refusal::Approval(code)
}

fn person(name: &str, roles: &[(Permission, &str, &str)], linked: Vec<SubjectId>) -> NewEnrollment {
    NewEnrollment {
        subject: human(name),
        kind: PrincipalKind::Human,
        credential: None,
        linked_identities: linked,
        roles: roles
            .iter()
            .map(|(p, t, q)| NewRole {
                permission: *p,
                tenant_id: t.to_string(),
                project_id: q.to_string(),
            })
            .collect(),
    }
}

// ---------------------------------------------------------------------------
// The world.

struct W {
    dir: PathBuf,
    ledger: SqliteLedger,
    effects: SqliteEffectStore,
    active: ActivePolicy,
    clock: TestClock,
    key: PermitKey,
    docs: Docs,
    snapshots: Snapshots,
    record_keys: MemoryKeys<AcceptanceRecordKey>,
    runner_keys: MemoryKeys<RunnerAttestationKey>,
}

impl Drop for W {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

impl W {
    /// Workflow wf-1 in `verifying` at revision 1 under the human requirement set, the
    /// administrator `root`, the signoff authority `sara` (linked to `extra_link`, if any)
    /// and the revoker `carol` in (fixture-tenant, fixture-project); record `acc-1` (`/2`,
    /// signoff `so-1`) and attestation `att-1` published.
    fn new(name: &str, sara_links: Vec<SubjectId>) -> W {
        let dir = std::env::temp_dir().join(format!("writ-m406-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        // The administrator `root` is bootstrapped through the separate entry point (S5, X8)
        // before the world takes ownership of the ledger.
        drop(SqliteLedger::create(&dir.join("ledger.db")).unwrap());
        assert_eq!(
            bootstrap_root_at(
                &dir.join("ledger.db"),
                &TestClock::at(now()),
                &Arc::new(RegistrationFixture::default()),
                &human("root"),
            ),
            Ok(1)
        );
        let channel = ApprovalChannel::new(
            Arc::new(TestVerifier::default()),
            Arc::new(RegistrationFixture::default()),
            "approval-listener",
        )
        .unwrap();
        let ledger = SqliteLedger::open(&dir.join("ledger.db"))
            .unwrap()
            .with_approval_channel(channel)
            .unwrap();
        let effects =
            SqliteEffectStore::create(&dir.join("effects.db"), ledger.ledger_id()).unwrap();
        let mut record_keys = MemoryKeys::new();
        record_keys.register(
            "acc-key-1",
            AcceptanceRecordKey::from_bytes(RECORD_KEY.to_vec()).unwrap(),
        );
        let mut runner_keys = MemoryKeys::new();
        runner_keys.register(
            "runner-key-1",
            RunnerAttestationKey::from_bytes(RUNNER_KEY.to_vec()).unwrap(),
        );
        let w = W {
            dir,
            ledger,
            effects,
            active: ActivePolicy::new(PolicyState::loaded(bundle())),
            clock: TestClock::at(now()),
            key: PermitKey::from_bytes(vec![0x44; 32]).unwrap(),
            docs: Docs::default(),
            snapshots: Snapshots::default(),
            record_keys,
            runner_keys,
        };
        w.snapshots
            .content
            .lock()
            .unwrap()
            .insert("snap-1".into(), sha('b'));
        w.enroll(person(
            "sara",
            &[(Permission::SignoffAuthority, T, P)],
            sara_links,
        ))
        .unwrap();
        w.enroll(person("carol", &[(Permission::Revoker, T, P)], vec![]))
            .unwrap();
        w.admin(AdminRequest::CreateWorkflow {
            key: wf(),
            task_id: "task-1".into(),
            initial_state: "planning".into(),
            artifact_snapshot_id: "snap-1".into(),
            artifact_digest: sha('b'),
        })
        .unwrap();
        w.admin(AdminRequest::ActivateAcceptancePolicy {
            tenant_id: T.into(),
            project_id: P.into(),
            requirements: requirements(),
            effect_prerequisites: vec![],
        })
        .unwrap();
        for e in ["ci-runner", "doc-check", "approval-service"] {
            w.admin(AdminRequest::RegisterEvaluator {
                entry: registry_entry(e),
            })
            .unwrap();
        }
        assert_eq!(
            w.promote(&transition("k0", "planning", "verifying", 0, None)),
            Ok(committed(1))
        );
        w.publish("acc-1", 1, "att-1", Some("so-1"));
        w
    }

    fn publish(&self, id: &str, revision: i64, att: &str, signoff: Option<&str>) {
        self.docs.put(id, record(id, revision, att, signoff));
        self.docs.put(att, attestation(att, id, revision));
    }

    fn now(&self) -> ObservedTime {
        let mut l: &SqliteLedger = &self.ledger;
        observe(&self.clock, &mut l).unwrap()
    }

    fn broker(&self) -> Broker<'_, SqliteLedger, SqliteEffectStore> {
        Broker::new(
            &self.active,
            &self.clock,
            &self.ledger,
            &self.effects,
            &self.key,
        )
    }

    fn trust(&self) -> Trust<'_> {
        Trust {
            records: &self.docs,
            attestations: &self.docs,
            record_keys: &self.record_keys,
            runner_keys: &self.runner_keys,
            snapshots: &self.snapshots,
        }
    }

    fn admin(&self, request: AdminRequest) -> Result<(), Refusal> {
        self.broker()
            .administer(&Operators, &alice(), &self.snapshots, request)
    }

    fn promote(&self, request: &Value) -> Result<PromotionOutcome, Refusal> {
        self.broker()
            .promote(&self.trust(), &verify(request), None)
            .result
    }

    fn request_signoff(&self, request: &Value) -> Result<Vec<String>, Refusal> {
        self.broker()
            .request_signoff(&self.trust(), &verify(request))
    }

    fn begin(
        &self,
        who: &SubjectId,
        op: &CeremonyOp,
        key: &str,
    ) -> Result<IssuedChallenge, Refusal> {
        self.ledger
            .begin_ceremony(&CeremonyBegin {
                op,
                subject: who,
                idempotency_key: key,
                now: self.now(),
            })
            .expect("store")
    }

    fn finish(
        &self,
        who: &SubjectId,
        op: &CeremonyOp,
        challenge_id: &str,
        key: &str,
    ) -> Result<CeremonyOutcome, Refusal> {
        self.ledger
            .finish_ceremony(&CeremonyFinish {
                op,
                challenge_id,
                response: format!("ok:cred-{}", who.subject).as_bytes(),
                idempotency_key: key,
                now: self.now(),
            })
            .expect("store")
    }

    fn ceremony(
        &self,
        who: &SubjectId,
        op: &CeremonyOp,
        key: &str,
    ) -> Result<CeremonyOutcome, Refusal> {
        let c = self.begin(who, op, key)?;
        self.finish(who, op, &c.challenge_id, key)
    }

    fn enroll(&self, e: NewEnrollment) -> Result<CeremonyOutcome, Refusal> {
        // The credential comes from the ledger's registration ceremony (S5, X8).
        let e = registered(&self.ledger, &|| self.now(), &human("root"), e);
        let key = format!("enroll-{}", e.subject.subject);
        self.ceremony(&human("root"), &enroll_op(e), &key)
    }

    fn revoke(
        &self,
        who: &str,
        target: RevocationTarget,
        key: &str,
    ) -> Result<CeremonyOutcome, Refusal> {
        let op = CeremonyOp::Revoke {
            target,
            reason: "test".into(),
        };
        self.ceremony(&human(who), &op, key)
    }

    fn count(&self, sql: &str) -> i64 {
        self.ledger
            .db()
            .conn
            .query_row(sql, [], |r| r.get(0))
            .unwrap()
    }

    fn state(&self) -> (String, i64) {
        self.ledger
            .db()
            .conn
            .query_row(
                "SELECT state, revision FROM workflows WHERE workflow_id = 'wf-1'",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .unwrap()
    }

    /// The ledger-wide order (I-8): (seq, kind, reference).
    fn sequence(&self) -> Vec<(i64, String, String)> {
        let db = self.ledger.db();
        let mut st = db
            .conn
            .prepare("SELECT seq, kind, reference FROM ledger_sequence ORDER BY seq")
            .unwrap();
        st.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap()
    }

    fn role_of(&self, subject: &str) -> String {
        self.ledger
            .db()
            .conn
            .query_row(
                "SELECT assignment_id FROM role_assignments WHERE subject = ?1 \
                 AND permission = 'signoff_authority'",
                [subject],
                |r| r.get(0),
            )
            .unwrap()
    }
}

/// The binding of signoff `id` for record `record_id` at `revision`.
fn binding(id: &str, record_id: &str, revision: i64) -> NewSignoff {
    NewSignoff {
        signoff_id: id.into(),
        tenant_id: T.into(),
        project_id: P.into(),
        task_id: "task-1".into(),
        workflow_id: "wf-1".into(),
        from_state: "verifying".into(),
        to_state: "accepted".into(),
        acceptance_record_id: record_id.into(),
        criterion_id: "signoff".into(),
        artifact_snapshot_id: "snap-1".into(),
        artifact_digest: sha('b'),
        acceptance_policy_id: "accept-code-review".into(),
        acceptance_policy_version: "3".into(),
        acceptance_policy_bundle_sha: sha('c'),
        state_revision: revision,
    }
}

fn signoff_op(b: NewSignoff, added: Vec<SubjectId>) -> CeremonyOp {
    signoff_op_until(b, added, None)
}

/// A signoff ceremony asking for an earlier expiry (Y1: it only shortens).
fn signoff_op_until(
    b: NewSignoff,
    added: Vec<SubjectId>,
    requested_expires_at: Option<Timestamp>,
) -> CeremonyOp {
    CeremonyOp::Signoff {
        binding: Box::new(b),
        parties: SignoffParties { added },
        requested_expires_at,
    }
}

/// Request and sign `so-1` for `acc-1` at revision 1 as `who`.
fn signed(w: &W, who: &str) -> Result<CeremonyOutcome, Refusal> {
    assert_eq!(
        w.request_signoff(&accept("k1", 1, "acc-1")),
        Ok(vec!["so-1".to_string()])
    );
    w.ceremony(
        &human(who),
        &signoff_op(binding("so-1", "acc-1", 1), vec![]),
        "so-k1",
    )
}

// ---------------------------------------------------------------------------
// X7 / S3: exclusions from authoritative state.

#[test]
fn signoff_exclusions_come_from_the_ledger_and_caller_input_only_adds() {
    // sara controls the requester identity (an explicit enrollment link, R1).
    let w = W::new("x7-linked", vec![requester()]);
    // No stored promotion context: nothing to sign.
    assert_eq!(
        w.begin(
            &human("sara"),
            &signoff_op(binding("so-1", "acc-1", 1), vec![]),
            "s0"
        )
        .err(),
        Some(ap(ApprovalCode::SignoffUnknown))
    );
    assert_eq!(
        w.request_signoff(&accept("k1", 1, "acc-1")),
        Ok(vec!["so-1".to_string()])
    );
    // S3 regression: before X7 the parties came from the caller, so a caller naming
    // anyone else as requester let sara (linked to the real requester) sign. Now the
    // stored requester is excluded whatever the caller passes.
    let op = signoff_op(
        binding("so-1", "acc-1", 1),
        vec![SubjectId::new("elsewhere", "someone-else")],
    );
    assert_eq!(
        w.ceremony(&human("sara"), &op, "s1"),
        Err(ap(ApprovalCode::SeparationViolated))
    );
    assert_eq!(w.count("SELECT count(*) FROM signoffs"), 0);
    // The displayed context names the exclusions; the stored signoff keeps them.
    w.enroll(person(
        "sid",
        &[(Permission::SignoffAuthority, T, P)],
        vec![],
    ))
    .unwrap();
    let out = w.ceremony(&human("sid"), &op, "s2").unwrap();
    assert_eq!(
        out.result,
        CeremonyResult::SignedOff {
            signoff_id: "so-1".into()
        }
    );
    let state = w.ledger.signoff("so-1").unwrap().unwrap();
    let ex = &state.signoff.fields().exclusions;
    assert_eq!(ex.requesters, [requester()]);
    assert_eq!(ex.linked_subjects, [human("sara")]);
    assert_eq!(
        ex.artifact_changers,
        [SubjectId::new("realm:ops", "ops:alice")]
    );
    assert_eq!(
        ex.policy_changers,
        [SubjectId::new("realm:ops", "ops:alice")]
    );
    assert_eq!(ex.added, [SubjectId::new("elsewhere", "someone-else")]);
    let shown = state.signoff.context();
    assert_eq!(
        shown
            .get("excluded")
            .and_then(|e| e.get("delegation_chain"))
            .and_then(Value::as_str),
        Some("unavailable")
    );
    // The challenge bound the fingerprint of exactly that context.
    let fingerprint: String = w
        .ledger
        .db()
        .conn
        .query_row(
            "SELECT context_fingerprint FROM challenges WHERE challenge_id = \
             (SELECT challenge_id FROM signoffs WHERE signoff_id = 'so-1')",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(fingerprint, state.signoff.fingerprint().unwrap().as_str());
}

#[test]
fn an_exclusion_committed_between_begin_and_finish_refuses_the_signoff() {
    let w = W::new("x7-between", vec![]);
    assert_eq!(
        w.request_signoff(&accept("k1", 1, "acc-1")),
        Ok(vec!["so-1".to_string()])
    );
    let op = signoff_op(binding("so-1", "acc-1", 1), vec![]);
    let c = w.begin(&human("sara"), &op, "s1").unwrap();
    // Another requester asks for the same signoff before the finish.
    w.request_signoff(&accept_as("k2", 1, "acc-1", "agent:session-2"))
        .unwrap();
    assert_eq!(
        w.finish(&human("sara"), &op, &c.challenge_id, "s1"),
        Err(ap(ApprovalCode::ChallengeInvalid(
            ChallengeRefusal::ContextMismatch
        )))
    );
    // The artifact and policy changer (durable admin events) never signs off.
    w.enroll(person(
        "ops:alice",
        &[(Permission::SignoffAuthority, T, P)],
        vec![],
    ))
    .unwrap();
    assert_eq!(
        w.ceremony(&human("ops:alice"), &op, "s2"),
        Err(ap(ApprovalCode::SeparationViolated))
    );
    // A context that disagrees with the binding refuses.
    let mut other = binding("so-1", "acc-1", 1);
    other.criterion_id = "review".into();
    assert_eq!(
        w.begin(&human("sara"), &signoff_op(other, vec![]), "s3")
            .err(),
        Some(ap(ApprovalCode::SignoffMismatch))
    );
    assert!(w.ceremony(&human("sara"), &op, "s4").is_ok());
}

#[test]
fn a_signoff_request_needs_a_v2_record_naming_a_signoff_and_writes_no_authority() {
    let w = W::new("x7-request", vec![]);
    w.publish("acc-v1", 1, "att-v1", None);
    assert_eq!(
        w.request_signoff(&accept("k1", 1, "acc-v1")),
        Err(Refusal::Acceptance(
            writ_broker::acceptance::AcceptanceCode::HumanUnavailable
        ))
    );
    assert_eq!(
        w.request_signoff(&accept("k1", 1, "acc-none")),
        Err(Refusal::Acceptance(
            writ_broker::acceptance::AcceptanceCode::RecordUnknown
        ))
    );
    let mut swapped = accept("k1", 1, "acc-1");
    swapped = set(
        &swapped,
        &["action", "attributes", "artifact_snapshot_id"],
        json::s("snap-2"),
    );
    assert_eq!(
        w.request_signoff(&swapped),
        Err(Refusal::Acceptance(
            writ_broker::acceptance::AcceptanceCode::BindingMismatch
        ))
    );
    assert_eq!(w.count("SELECT count(*) FROM signoff_requests"), 0);
    // Identical requests are stored once.
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    assert_eq!(w.count("SELECT count(*) FROM signoff_requests"), 1);
    // A /1 record with a human criterion keeps being refused at promotion.
    assert_eq!(
        w.promote(&accept("k9", 1, "acc-v1")),
        Err(Refusal::Acceptance(
            writ_broker::acceptance::AcceptanceCode::HumanUnavailable
        ))
    );
}

// ---------------------------------------------------------------------------
// M4-06: use-time verification and atomic consumption.

#[test]
fn governed_realm_refuses_an_unbound_signoff_at_issue_and_promotion() {
    let w = W::new("governed-signoff", vec![]);
    signed(&w, "sara").unwrap();
    crate::m4_approval_tests::require_session_lineage(&w.ledger, ADAPTER);
    assert_eq!(
        w.promote(&accept("late", 1, "acc-1")),
        Err(ap(ApprovalCode::SeparationViolated))
    );
    assert!(!w.ledger.signoff("so-1").unwrap().unwrap().consumed);
    assert_eq!(w.state().1, 1);

    // A request contributed by the governed realm still requires its chain
    // when a separately authenticated adapter later presents the transition.
    let w = W::new("governed-signoff-mixed", vec![]);
    signed(&w, "sara").unwrap();
    let other = "writ-host-adapter:other";
    let request = set(
        &accept("cross-realm", 1, "acc-1"),
        &["principal", "verified_by"],
        json::s(other),
    );
    let key = writ_broker::keys::IngressKey::from_bytes(vec![0x41; 32]).unwrap();
    let seal = writ_broker::ingress::Seal::create(&request, other, &key)
        .unwrap()
        .to_value();
    let mut keys = writ_broker::keys::MemoryKeyRing::new();
    keys.register(other, key);
    let verified = writ_broker::ingress::verify_ingress(&request, Some(&seal), &keys).unwrap();
    w.broker().request_signoff(&w.trust(), &verified).unwrap();
    crate::m4_approval_tests::require_session_lineage(&w.ledger, other);
    assert_eq!(
        w.promote(&accept("late", 1, "acc-1")),
        Err(ap(ApprovalCode::SeparationViolated))
    );
    assert!(!w.ledger.signoff("so-1").unwrap().unwrap().consumed);
    assert_eq!(w.state().1, 1);

    let w = W::new("governed-signoff-pending", vec![]);
    crate::m4_approval_tests::require_session_lineage(&w.ledger, ADAPTER);
    assert_eq!(
        signed(&w, "sara"),
        Err(ap(ApprovalCode::SeparationViolated))
    );
    assert!(w.ledger.signoff("so-1").unwrap().is_none());
}
#[test]
fn a_valid_signoff_is_consumed_atomically_with_the_promotion_and_retries_replay() {
    let w = W::new("m406-commit", vec![]);
    signed(&w, "sara").unwrap();
    let before = w.sequence();
    assert_eq!(w.promote(&accept("k1", 1, "acc-1")), Ok(committed(2)));
    assert_eq!(w.state(), ("accepted".into(), 2));
    assert_eq!(
        w.count("SELECT count(*) FROM consumed_signoffs WHERE signoff_id = 'so-1' AND idempotency_key = 'k1'"),
        1
    );
    assert_eq!(
        w.count("SELECT count(*) FROM consumed_records WHERE acceptance_record_id = 'acc-1'"),
        1
    );
    assert!(w.ledger.signoff("so-1").unwrap().unwrap().consumed);
    // I-8: the signoff precedes the promotion that consumed it, each in its own row.
    let after = w.sequence();
    assert_eq!(after.len(), before.len() + 1);
    let last = after.last().unwrap();
    assert_eq!(
        (last.1.as_str(), last.2.as_str()),
        ("promotion", "promotion:wf-1:2")
    );
    assert!(before.iter().any(|(_, k, _)| k == "signoff"));
    // An identical retry replays the receipt; nothing is consumed again.
    assert_eq!(
        w.promote(&accept("k1", 1, "acc-1")),
        Ok(PromotionOutcome::Replayed {
            revision: 2,
            receipt_id: "promotion:wf-1:2".into()
        })
    );
    assert_eq!(w.count("SELECT count(*) FROM consumed_signoffs"), 1);
    assert_eq!(w.sequence().len(), after.len());
}

#[test]
fn a_consumed_signoff_never_authorizes_another_promotion() {
    let w = W::new("m406-consumed", vec![]);
    signed(&w, "sara").unwrap();
    assert_eq!(w.promote(&accept("k1", 1, "acc-1")), Ok(committed(2)));
    // Back to verifying (unprotected), then a fresh record naming the consumed signoff.
    assert_eq!(
        w.promote(&transition("k2", "accepted", "verifying", 2, None)),
        Ok(committed(3))
    );
    w.publish("acc-2", 3, "att-2", Some("so-1"));
    let refusals = w.count("SELECT count(*) FROM audit_refusals");
    // The signoff is bound to acc-1 at revision 1: a mismatch before it is ever reused.
    assert_eq!(
        w.promote(&accept("k3", 3, "acc-2")),
        Err(ap(ApprovalCode::SignoffMismatch))
    );
    assert_eq!(w.state(), ("verifying".into(), 3));
    assert_eq!(w.count("SELECT count(*) FROM consumed_records"), 1);
    assert_eq!(w.count("SELECT count(*) FROM audit_refusals"), refusals + 1);
}

#[test]
fn an_unknown_or_unsigned_signoff_refuses_and_changes_nothing() {
    let w = W::new("m406-unknown", vec![]);
    // Forged reference: the record names a signoff nobody signed.
    assert_eq!(
        w.promote(&accept("k1", 1, "acc-1")),
        Err(ap(ApprovalCode::SignoffUnknown))
    );
    assert_eq!(w.state(), ("verifying".into(), 1));
    assert_eq!(w.count("SELECT count(*) FROM consumed_records"), 0);
    assert_eq!(w.count("SELECT count(*) FROM consumed_signoffs"), 0);
    // The key stays usable: sign, then the same key commits.
    signed(&w, "sara").unwrap();
    assert_eq!(w.promote(&accept("k1", 1, "acc-1")), Ok(committed(2)));
}

#[test]
fn an_expired_signoff_refuses_at_trusted_time() {
    let w = W::new("m406-expired", vec![]);
    signed(&w, "sara").unwrap();
    w.clock
        .set(Timestamp::parse_strict("2026-11-07T11:25:00Z").unwrap());
    assert_eq!(
        w.promote(&accept("k1", 1, "acc-1")),
        Err(ap(ApprovalCode::SignoffExpired))
    );
    assert_eq!(w.count("SELECT count(*) FROM consumed_signoffs"), 0);
}

#[test]
fn separation_is_rechecked_against_the_promoting_requester() {
    // sara controls agent:session-2, which never asked for the signoff.
    let w = W::new(
        "m406-separation",
        vec![SubjectId::new(ADAPTER, "agent:session-2")],
    );
    signed(&w, "sara").unwrap();
    assert_eq!(
        w.promote(&accept_as("k1", 1, "acc-1", "agent:session-2")),
        Err(ap(ApprovalCode::SeparationViolated))
    );
    assert_eq!(w.state(), ("verifying".into(), 1));
    // Another requester commits.
    assert_eq!(w.promote(&accept("k2", 1, "acc-1")), Ok(committed(2)));
}

#[test]
fn revoking_the_signoff_credential_subject_or_role_before_promotion_refuses() {
    for (n, target) in ["signoff", "credential", "subject", "role"]
        .iter()
        .enumerate()
    {
        let w = W::new(&format!("m406-revoked-{target}"), vec![]);
        signed(&w, "sara").unwrap();
        let (who, t) = revocation(&w, target);
        w.revoke(who, t, &format!("r{n}")).unwrap();
        assert_eq!(
            w.promote(&accept("k1", 1, "acc-1")),
            Err(ap(ApprovalCode::SignoffRevoked)),
            "{target}"
        );
        assert_eq!(w.state(), ("verifying".into(), 1), "{target}");
        assert_eq!(
            w.count("SELECT count(*) FROM consumed_signoffs"),
            0,
            "{target}"
        );
    }
}

fn revocation(w: &W, target: &str) -> (&'static str, RevocationTarget) {
    match target {
        "signoff" => ("carol", RevocationTarget::Signoff("so-1".into())),
        "credential" => ("root", RevocationTarget::Credential("cred-sara".into())),
        "subject" => ("root", RevocationTarget::Subject(human("sara"))),
        _ => ("root", RevocationTarget::Role(w.role_of("sara"))),
    }
}

#[test]
fn sixteen_concurrent_promotions_consume_the_signoff_once() {
    let w = W::new("m406-race", vec![]);
    signed(&w, "sara").unwrap();
    let barrier = Barrier::new(16);
    let results: Vec<Result<PromotionOutcome, Refusal>> = thread::scope(|s| {
        let handles: Vec<_> = (0..16)
            .map(|i| {
                let (w, barrier) = (&w, &barrier);
                s.spawn(move || {
                    barrier.wait();
                    w.promote(&accept(&format!("race-{i}"), 1, "acc-1"))
                })
            })
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });
    assert_eq!(results.iter().filter(|r| r.is_ok()).count(), 1);
    assert!(results
        .iter()
        .filter(|r| r.is_err())
        .all(|r| r.as_ref().unwrap_err().code() == "REVISION_CONFLICT"));
    assert_eq!(w.count("SELECT count(*) FROM consumed_signoffs"), 1);
    assert_eq!(
        w.count("SELECT count(*) FROM ledger_sequence WHERE kind = 'promotion'"),
        2
    );
}

// ---------------------------------------------------------------------------
// M4-12 / CO-PROP-02: the actual order of concurrent revocation and promotion.

/// What one race committed: the promotion's answer, the revocation's answer, the
/// ledger-wide order and the revocation's recorded use state.
struct Race {
    promotion: Result<PromotionOutcome, Refusal>,
    revocation: Result<CeremonyOutcome, Refusal>,
    /// Sequence number of the promotion row, if one committed.
    promotion_seq: Option<i64>,
    /// Sequence number of the revocation row, if one committed.
    revocation_seq: Option<i64>,
    use_state: Option<String>,
    consumed: i64,
}

/// The exact ordering rule (checked from durable evidence, not a set of allowed outcomes):
/// the revocation always commits; the promotion commits if and only if its sequence row
/// precedes the revocation's, and then the revocation records the signoff `consumed` (for
/// a signoff target) and the signoff is consumed once; otherwise the promotion wrote no
/// row, consumed nothing and refused `SIGNOFF_REVOKED`, and a signoff revocation recorded
/// `unused`.
fn check_order(target: &str, r: &Race) -> Result<(), String> {
    let rev = r
        .revocation_seq
        .ok_or("the revocation did not commit a sequence row")?;
    if r.revocation.is_err() {
        return Err("the revocation was refused".into());
    }
    let signoff_target = target == "signoff";
    match (&r.promotion, r.promotion_seq) {
        (Ok(PromotionOutcome::Committed { .. }), Some(p)) => {
            if p >= rev {
                return Err(format!(
                    "promotion committed at {p} after the revocation at {rev}"
                ));
            }
            if r.consumed != 1 {
                return Err("committed promotion did not consume the signoff once".into());
            }
            let want = if signoff_target {
                "consumed"
            } else {
                "not_applicable"
            };
            if r.use_state.as_deref() != Some(want) {
                return Err(format!("use state {:?}, want {want}", r.use_state));
            }
        }
        (Err(e), None) => {
            if e.code() != "SIGNOFF_REVOKED" {
                return Err(format!(
                    "promotion refused {}, want SIGNOFF_REVOKED",
                    e.code()
                ));
            }
            if r.consumed != 0 {
                return Err("a refused promotion consumed the signoff".into());
            }
            let want = if signoff_target {
                "unused"
            } else {
                "not_applicable"
            };
            if r.use_state.as_deref() != Some(want) {
                return Err(format!("use state {:?}, want {want}", r.use_state));
            }
        }
        (p, s) => return Err(format!("promotion {p:?} with sequence row {s:?}")),
    }
    Ok(())
}

fn race(n: usize, target: &str) -> Race {
    // Stagger the revocation (0 to 33 ms) so both commit orders occur; the rule is checked
    // from the recorded order whichever commits first.
    race_with(
        n,
        target,
        std::time::Duration::ZERO,
        std::time::Duration::from_micros(n as u64 * 3_000),
    )
}

/// One race with the promotion started after `promotion_delay` and the revocation's finish
/// after `revocation_delay` (both after a common barrier).
fn race_with(
    n: usize,
    target: &str,
    promotion_delay: std::time::Duration,
    revocation_delay: std::time::Duration,
) -> Race {
    let w = W::new(&format!("m412-{target}-{n}"), vec![]);
    signed(&w, "sara").unwrap();
    let (who, t) = revocation(&w, target);
    let op = CeremonyOp::Revoke {
        target: t,
        reason: "race".into(),
    };
    let c = w.begin(&human(who), &op, "race-r").unwrap();
    let barrier = Barrier::new(2);
    let (promotion, revocation) = thread::scope(|s| {
        let p = s.spawn(|| {
            barrier.wait();
            thread::sleep(promotion_delay);
            w.promote(&accept("race-p", 1, "acc-1"))
        });
        let r = s.spawn(|| {
            barrier.wait();
            thread::sleep(revocation_delay);
            w.finish(&human(who), &op, &c.challenge_id, "race-r")
        });
        (p.join().unwrap(), r.join().unwrap())
    });
    let seq = |kind: &str| {
        w.sequence()
            .into_iter()
            .filter(|(_, k, r)| k == kind && (kind != "promotion" || r == "promotion:wf-1:2"))
            .map(|(s, _, _)| s)
            .next_back()
    };
    let use_state = w
        .ledger
        .db()
        .conn
        .query_row(
            "SELECT use_state FROM revocations ORDER BY seq DESC LIMIT 1",
            [],
            |r| r.get(0),
        )
        .ok();
    Race {
        promotion_seq: seq("promotion"),
        revocation_seq: seq("revocation"),
        use_state,
        consumed: w.count("SELECT count(*) FROM consumed_signoffs"),
        promotion,
        revocation,
    }
}

#[test]
fn concurrent_revocation_and_promotion_follow_the_recorded_ledger_order() {
    // Every trial must satisfy the exact ordering rule. Twelve staggered trials per target,
    // then further trials (bounded: at most MAX_TRIALS per target) until both commit orders
    // have been observed: alternately the promotion or the revocation starts late, by a
    // growing delay, so scheduling under a loaded parallel test run cannot leave one order
    // unexercised. The per-trial rule is never relaxed.
    const MAX_TRIALS: usize = 200;
    let mut seen = std::collections::BTreeSet::new();
    for target in ["signoff", "credential", "subject", "role"] {
        let mut n = 0;
        while n < 12 || !(seen.contains(&(target, true)) && seen.contains(&(target, false))) {
            assert!(
                n < MAX_TRIALS,
                "{target}: both orders not observed in {n} trials"
            );
            let r = if n < 12 {
                race(n, target)
            } else {
                let delay = std::time::Duration::from_millis(5 * (1 + (n as u64 - 12) / 2));
                if n % 2 == 0 {
                    race_with(n, target, delay, std::time::Duration::ZERO)
                } else {
                    race_with(n, target, std::time::Duration::ZERO, delay)
                }
            };
            if let Err(e) = check_order(target, &r) {
                panic!("{target} trial {n}: {e}");
            }
            seen.insert((target, r.promotion.is_ok()));
            n += 1;
        }
    }
    // Both commit orders occurred for every target (the rule above holds for whichever
    // committed first).
    for target in ["signoff", "credential", "subject", "role"] {
        assert!(
            seen.contains(&(target, true)),
            "{target}: no promotion-first trial"
        );
        assert!(
            seen.contains(&(target, false)),
            "{target}: no revocation-first trial"
        );
    }
}

#[test]
fn the_ordering_rule_rejects_mutant_histories() {
    let committed_race = || Race {
        promotion: Ok(committed(2)),
        revocation: Err(ap(ApprovalCode::SignoffRevoked)),
        promotion_seq: Some(10),
        revocation_seq: Some(11),
        use_state: Some("consumed".into()),
        consumed: 1,
    };
    let ok_revocation = || {
        Ok(CeremonyOutcome {
            result: CeremonyResult::Revoked {
                use_state: UseState::Consumed,
            },
            ledger_seq: 11,
            replayed: false,
        })
    };
    let good = Race {
        revocation: ok_revocation(),
        ..committed_race()
    };
    assert_eq!(check_order("signoff", &good), Ok(()));
    // Mutants: wrong revocation precedence (promotion after the revocation).
    let late = Race {
        promotion_seq: Some(12),
        revocation: ok_revocation(),
        ..committed_race()
    };
    assert!(check_order("signoff", &late).is_err());
    // Hidden consumption: a refused promotion that consumed the signoff.
    let hidden = Race {
        promotion: Err(ap(ApprovalCode::SignoffRevoked)),
        promotion_seq: None,
        use_state: Some("unused".into()),
        consumed: 1,
        revocation: ok_revocation(),
        ..committed_race()
    };
    assert!(check_order("signoff", &hidden).is_err());
    // A committed promotion without its sequence row.
    let unordered = Race {
        promotion_seq: None,
        revocation: ok_revocation(),
        ..committed_race()
    };
    assert!(check_order("signoff", &unordered).is_err());
    // A revocation recorded as unused although the promotion consumed first.
    let misrecorded = Race {
        use_state: Some("unused".into()),
        revocation: ok_revocation(),
        ..committed_race()
    };
    assert!(check_order("signoff", &misrecorded).is_err());
    // A refused promotion with another code than SIGNOFF_REVOKED.
    let other = Race {
        promotion: Err(ap(ApprovalCode::SignoffUnknown)),
        promotion_seq: None,
        use_state: Some("unused".into()),
        consumed: 0,
        revocation: ok_revocation(),
        ..committed_race()
    };
    assert!(check_order("signoff", &other).is_err());
    // A refused revocation.
    assert!(check_order("signoff", &committed_race()).is_err());
}

// ---------------------------------------------------------------------------
// D-043 item 1: the production regression behind the approved sc-12 difference. The frozen
// case's intended invariant, through the production broker with authenticated human signoff
// on the M4 ceremony: a promotion with an invalid binding is refused without a promotion
// receipt, any evidence or signoff consumption or any effect; the corrected request then
// commits with the same, previously unreserved idempotency key. Only the refusal audit and
// the trusted-time floor are written by the refusal. No inline agent record is trusted
// (records come from the trusted store by id) and no immutable evidence changes.

/// Everything a refused promotion must leave untouched.
fn untouched(w: &W, key: &str) {
    assert_eq!(w.state(), ("verifying".into(), 1));
    assert_eq!(
        w.count(&format!(
            "SELECT count(*) FROM promotion_receipts WHERE idempotency_key = '{key}'"
        )),
        0
    );
    // Only the setup promotion (planning to verifying, key k0) holds a receipt.
    assert_eq!(w.count("SELECT count(*) FROM promotion_receipts"), 1);
    assert_eq!(w.count("SELECT count(*) FROM consumed_records"), 0);
    assert_eq!(w.count("SELECT count(*) FROM consumed_attestations"), 0);
    assert_eq!(w.count("SELECT count(*) FROM consumed_signoffs"), 0);
    assert_eq!(
        w.count("SELECT count(*) FROM ledger_sequence WHERE kind = 'promotion'"),
        1
    );
    assert_eq!(w.count("SELECT count(*) FROM receipts"), 0);
    let effects: i64 = w
        .effects
        .db()
        .conn
        .query_row("SELECT count(*) FROM effects", [], |r| r.get(0))
        .unwrap();
    assert_eq!(effects, 0);
}

#[test]
fn sc12_refused_invalid_binding_consumes_nothing_then_the_same_key_succeeds() {
    let w = W::new("d043-sc12", vec![]);
    // The human criterion is signed on the production ceremony (authenticated reviewer).
    signed(&w, "sara").unwrap();
    let evidence = |id: &str| w.docs.docs.lock().unwrap().get(id).cloned();
    let record_before = evidence("acc-1");
    let attestation_before = evidence("att-1");
    let signoff_before = w.ledger.signoff("so-1").unwrap().unwrap();
    // The key has never been reserved.
    assert_eq!(
        w.count("SELECT count(*) FROM promotion_receipts WHERE idempotency_key = 'k-sc12'"),
        0
    );
    let audit_sql = "SELECT (SELECT value FROM meta JOIN promotion_receipts
        ON meta.key = 'workflow-promotion-audit-v1/' || receipt_id
        WHERE idempotency_key = 'k-sc12')";
    let refusals = w.count("SELECT count(*) FROM audit_refusals");
    // Invalid binding: the request's acceptance attributes name another snapshot than the
    // trusted record acc-1 binds.
    let invalid = set(
        &accept("k-sc12", 1, "acc-1"),
        &["action", "attributes", "artifact_snapshot_id"],
        json::s("snap-2"),
    );
    let refused = w.promote(&invalid);
    assert!(refused.is_err(), "{refused:?}");
    untouched(&w, "k-sc12");
    // The refusal is audited (permitted), nothing else.
    assert_eq!(w.count("SELECT count(*) FROM audit_refusals"), refusals + 1);
    // Immutable evidence and the signoff are unchanged and unconsumed.
    assert_eq!(evidence("acc-1"), record_before);
    assert_eq!(evidence("att-1"), attestation_before);
    let signoff_after = w.ledger.signoff("so-1").unwrap().unwrap();
    assert_eq!(signoff_after, signoff_before);
    assert!(!signoff_after.consumed);
    assert_eq!(w.text(audit_sql), None);
    // The corrected request with the same key commits and consumes exactly once.
    assert_eq!(w.promote(&accept("k-sc12", 1, "acc-1")), Ok(committed(2)));
    assert_eq!(w.state(), ("accepted".into(), 2));
    assert_eq!(
        w.count("SELECT count(*) FROM promotion_receipts WHERE idempotency_key = 'k-sc12'"),
        1
    );
    assert_eq!(
        w.count("SELECT count(*) FROM consumed_signoffs WHERE signoff_id = 'so-1' AND idempotency_key = 'k-sc12'"),
        1
    );
    assert_eq!(
        w.count("SELECT count(*) FROM consumed_records WHERE acceptance_record_id = 'acc-1'"),
        1
    );
    let raw = w.text(audit_sql).unwrap();
    let audit = parse(&raw);
    let request = accept("k-sc12", 1, "acc-1");
    assert_eq!(audit.get("record"), Some(&json::s("acc-1")));
    assert_eq!(
        audit.get("authorization_policy"),
        Some(&json::s(bundle().sha.as_str()))
    );
    assert_eq!(audit.get("grant_sha256"), Some(&Value::Null));
    let criteria = audit.get("criteria").and_then(Value::as_arr).unwrap();
    assert_eq!(criteria.len(), 3);
    for (id, evaluator, trust, attestation, signoff) in [
        ("build", "ci-runner", "M", Some("att-1"), None),
        ("docs", "doc-check", "E", None, None),
        ("signoff", "approval-service", "H", None, Some("so-1")),
    ] {
        let row = criteria
            .iter()
            .find(|c| c.get("criterion") == Some(&json::s(id)))
            .unwrap();
        assert_eq!(row.get("evaluation"), Some(&json::s(&format!("eval-{id}"))));
        assert_eq!(row.get("evaluator"), Some(&json::s(evaluator)));
        assert_eq!(row.get("trust"), Some(&json::s(trust)));
        assert_eq!(row.get("reported_mandatory"), Some(&Value::Bool(true)));
        assert_eq!(row.get("reported_result"), Some(&json::s("pass")));
        assert_eq!(
            row.get("attestation"),
            Some(&attestation.map_or(Value::Null, json::s))
        );
        assert_eq!(
            row.get("signoff"),
            Some(&signoff.map_or(Value::Null, json::s))
        );
        assert_eq!(row.get("resolved_evidence"), Some(&Value::Arr(vec![])));
    }
    assert!(matches!(
        w.promote(&request),
        Ok(PromotionOutcome::Replayed { revision: 2, .. })
    ));
    assert_eq!(w.text(audit_sql).as_deref(), Some(raw.as_str()));
}

// ---------------------------------------------------------------------------
// D-043 item 2 (Y1): server-controlled signoff expiry, at most 600 s.

fn at(s: &str) -> Timestamp {
    Timestamp::parse_strict(s).unwrap()
}

static REOPENS: AtomicU64 = AtomicU64::new(0);

impl W {
    /// Close the ledger and open it again with the same channel kind (a restart).
    fn reopen(&mut self) {
        let path = self.dir.join("ledger.db");
        let n = REOPENS.fetch_add(1, Ordering::SeqCst);
        drop(std::mem::replace(
            &mut self.ledger,
            SqliteLedger::create(&self.dir.join(format!("placeholder-{n}.db"))).unwrap(),
        ));
        let channel = ApprovalChannel::new(
            Arc::new(TestVerifier::default()),
            Arc::new(RegistrationFixture::default()),
            "approval-listener",
        )
        .unwrap();
        drop(std::mem::replace(
            &mut self.ledger,
            SqliteLedger::open(&path)
                .unwrap()
                .with_approval_channel(channel)
                .unwrap(),
        ));
    }

    fn text(&self, sql: &str) -> Option<String> {
        self.ledger
            .db()
            .conn
            .query_row(sql, [], |r| r.get(0))
            .unwrap()
    }

    /// The stored signoff `so-1`'s (issued_at, expires_at).
    fn signoff_interval(&self) -> (Timestamp, Timestamp) {
        let s = self.ledger.signoff("so-1").unwrap().unwrap();
        (s.signoff.fields().issued_at, s.signoff.fields().expires_at)
    }
}

#[test]
fn y1_expiry_is_fixed_at_begin_stored_fingerprinted_and_taken_exactly_at_finish() {
    let w = W::new("y1-fixed", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    // The stored promotion context carries its trusted deadline: the earliest of the record
    // expiry (12:00) and the human criterion's freshness (11:30); no request deadline.
    assert_eq!(
        w.text("SELECT deadline_at FROM signoff_requests WHERE signoff_id = 'so-1'"),
        Some("2026-11-07T11:30:00Z".into())
    );
    let op = signoff_op(binding("so-1", "acc-1", 1), vec![]);
    let c = w.begin(&human("sara"), &op, "so-k1").unwrap();
    // Fixed before the challenge: now (11:00) + 600 s; the challenge lives min(120 s, expiry).
    assert_eq!(
        w.text("SELECT signoff_expires_at FROM challenges WHERE operation = 'signoff'"),
        Some("2026-11-07T11:10:00Z".into())
    );
    assert_eq!(c.expires_at, at("2026-11-07T11:02:00Z"));
    // Finishing later never moves it.
    w.clock.set(at("2026-11-07T11:01:30Z"));
    w.finish(&human("sara"), &op, &c.challenge_id, "so-k1")
        .unwrap();
    assert_eq!(
        w.signoff_interval(),
        (at("2026-11-07T11:01:30Z"), at("2026-11-07T11:10:00Z"))
    );
    // Displayed and fingerprinted: the challenge bound the context naming that expiry.
    let state = w.ledger.signoff("so-1").unwrap().unwrap();
    assert_eq!(
        state
            .signoff
            .context()
            .get("expires_at")
            .and_then(Value::as_str),
        Some("2026-11-07T11:10:00Z")
    );
    assert_eq!(
        w.text("SELECT context_fingerprint FROM challenges WHERE operation = 'signoff'"),
        Some(state.signoff.fingerprint().unwrap().as_str().to_string())
    );
    // Other ceremonies store no signoff expiry.
    assert_eq!(
        w.count("SELECT count(*) FROM challenges WHERE operation <> 'signoff' AND signoff_expires_at IS NOT NULL"),
        0
    );
}

#[test]
fn y1_exact_boundary_at_expiry_refused_one_second_before_accepted() {
    for (n, (time, accepted)) in [
        ("2026-11-07T11:09:59Z", true),
        ("2026-11-07T11:10:00Z", false),
    ]
    .into_iter()
    .enumerate()
    {
        let w = W::new(&format!("y1-boundary-{n}"), vec![]);
        signed(&w, "sara").unwrap();
        assert_eq!(w.signoff_interval().1, at("2026-11-07T11:10:00Z"));
        w.clock.set(at(time));
        let result = w.promote(&accept("k1", 1, "acc-1"));
        if accepted {
            assert_eq!(result, Ok(committed(2)), "{time}");
        } else {
            assert_eq!(result, Err(ap(ApprovalCode::SignoffExpired)), "{time}");
            assert_eq!(result.unwrap_err().diagnostic(), None);
            untouched(&w, "k1");
        }
    }
}

#[test]
fn y1_expiry_survives_a_restart_and_a_clock_rollback_never_revives_it() {
    let mut w = W::new("y1-restart", vec![]);
    signed(&w, "sara").unwrap();
    let before = w.signoff_interval();
    w.reopen();
    // The stored expiry is unchanged after the restart and still enforced.
    assert_eq!(w.signoff_interval(), before);
    w.clock.set(at("2026-11-07T11:10:00Z"));
    assert_eq!(
        w.promote(&accept("k1", 1, "acc-1")),
        Err(ap(ApprovalCode::SignoffExpired))
    );
    // The refused promotion persisted the trusted-time floor at 11:10: a clock set back to
    // 11:05 (inside the signoff's lifetime) is behind the floor and refused, also after
    // another restart; the signoff is never revived and nothing is consumed.
    assert_eq!(
        w.count("SELECT floor_s FROM time_floor"),
        at("2026-11-07T11:10:00Z").unix_seconds()
    );
    w.clock.set(at("2026-11-07T11:05:00Z"));
    let rolled_back = w.promote(&accept("k1", 1, "acc-1"));
    assert_eq!(
        rolled_back.as_ref().map_err(|r| r.code()),
        Err("TIME_UNAVAILABLE")
    );
    w.reopen();
    let rolled_back = w.promote(&accept("k1", 1, "acc-1"));
    assert_eq!(
        rolled_back.as_ref().map_err(|r| r.code()),
        Err("TIME_UNAVAILABLE")
    );
    untouched(&w, "k1");
    assert_eq!(w.signoff_interval(), before);
}

#[test]
fn y1_delayed_ceremony_completion_never_extends_the_expiry() {
    // Finish after the challenge expired (120 s): refused, nothing signed.
    let w = W::new("y1-delayed", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    let op = signoff_op(binding("so-1", "acc-1", 1), vec![]);
    let c = w.begin(&human("sara"), &op, "so-k1").unwrap();
    w.clock.set(at("2026-11-07T11:02:00Z"));
    assert_eq!(
        w.finish(&human("sara"), &op, &c.challenge_id, "so-k1"),
        Err(ap(ApprovalCode::ChallengeInvalid(
            ChallengeRefusal::Expired
        )))
    );
    assert_eq!(w.count("SELECT count(*) FROM signoffs"), 0);
    // A new ceremony computes a new expiry from the current trusted time (renewal is a new
    // ceremony; nothing is extended in place).
    let c = w.begin(&human("sara"), &op, "so-k2").unwrap();
    w.finish(&human("sara"), &op, &c.challenge_id, "so-k2")
        .unwrap();
    assert_eq!(
        w.signoff_interval(),
        (at("2026-11-07T11:02:00Z"), at("2026-11-07T11:12:00Z"))
    );

    // Near the signoff's expiry: a requested expiry 30 s ahead bounds the challenge too;
    // finishing one second before it signs with exactly that expiry, which then refuses
    // at the boundary.
    let w = W::new("y1-near", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    let op = signoff_op_until(
        binding("so-1", "acc-1", 1),
        vec![],
        Some(at("2026-11-07T11:00:30Z")),
    );
    let c = w.begin(&human("sara"), &op, "so-k1").unwrap();
    assert_eq!(c.expires_at, at("2026-11-07T11:00:30Z"));
    w.clock.set(at("2026-11-07T11:00:29Z"));
    w.finish(&human("sara"), &op, &c.challenge_id, "so-k1")
        .unwrap();
    assert_eq!(
        w.signoff_interval(),
        (at("2026-11-07T11:00:29Z"), at("2026-11-07T11:00:30Z"))
    );
    w.clock.set(at("2026-11-07T11:00:30Z"));
    assert_eq!(
        w.promote(&accept("k1", 1, "acc-1")),
        Err(ap(ApprovalCode::SignoffExpired))
    );
    untouched(&w, "k1");
}

#[test]
fn y1_requested_lifetime_only_shortens_and_invalid_intervals_refuse() {
    let w = W::new("y1-requested", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    let b = || binding("so-1", "acc-1", 1);
    // A requested expiry at or before trusted time: SIGNOFF_MISMATCH, invalid interval;
    // no challenge is issued.
    for requested in ["2026-11-07T11:00:00Z", "2026-11-07T10:00:00Z"] {
        let refused = w
            .begin(
                &human("sara"),
                &signoff_op_until(b(), vec![], Some(at(requested))),
                "so-bad",
            )
            .unwrap_err();
        assert_eq!(refused, ap(ApprovalCode::SignoffIntervalInvalid));
        assert_eq!(refused.code(), "SIGNOFF_MISMATCH");
        assert_eq!(refused.diagnostic(), Some("signoff: invalid interval"));
    }
    assert_eq!(
        w.count("SELECT count(*) FROM challenges WHERE operation = 'signoff'"),
        0
    );
    // An excessive requested lifetime (one hour) is clamped to 600 s, never extended.
    let op = signoff_op_until(b(), vec![], Some(at("2026-11-07T12:00:00Z")));
    let c = w.begin(&human("sara"), &op, "so-long").unwrap();
    assert_eq!(
        w.text(&format!(
            "SELECT signoff_expires_at FROM challenges WHERE challenge_id = '{}'",
            c.challenge_id
        )),
        Some("2026-11-07T11:10:00Z".into())
    );
    // The finish never reads the caller's field: presenting another requested expiry at
    // finish still signs with the stored value.
    let other = signoff_op_until(b(), vec![], Some(at("2026-11-07T13:00:00Z")));
    w.finish(&human("sara"), &other, &c.challenge_id, "so-long")
        .unwrap();
    assert_eq!(w.signoff_interval().1, at("2026-11-07T11:10:00Z"));

    // An earlier request shortens it.
    let w = W::new("y1-shorter", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    let op = signoff_op_until(b(), vec![], Some(at("2026-11-07T11:05:00Z")));
    w.ceremony(&human("sara"), &op, "so-k1").unwrap();
    assert_eq!(w.signoff_interval().1, at("2026-11-07T11:05:00Z"));
}

#[test]
fn y1_trusted_deadlines_bound_the_expiry_and_a_passed_deadline_refuses() {
    // The sealed request's deadline (11:04) is earlier than 600 s and the record's.
    let w = W::new("y1-deadline", vec![]);
    let request = set(
        &accept("k1", 1, "acc-1"),
        &["deadline_at"],
        json::s("2026-11-07T11:04:00Z"),
    );
    w.request_signoff(&request).unwrap();
    assert_eq!(
        w.text("SELECT deadline_at FROM signoff_requests"),
        Some("2026-11-07T11:04:00Z".into())
    );
    let op = signoff_op(binding("so-1", "acc-1", 1), vec![]);
    w.ceremony(&human("sara"), &op, "so-k1").unwrap();
    assert_eq!(w.signoff_interval().1, at("2026-11-07T11:04:00Z"));

    // The human criterion's freshness (11:30) has passed: SIGNOFF_EXPIRED, no challenge.
    let w = W::new("y1-passed", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    w.clock.set(at("2026-11-07T11:30:00Z"));
    assert_eq!(
        w.begin(&human("sara"), &op, "so-k1").unwrap_err(),
        ap(ApprovalCode::SignoffExpired)
    );
    assert_eq!(
        w.count("SELECT count(*) FROM challenges WHERE operation = 'signoff'"),
        0
    );

    // A stored promotion context without a deadline bounds nothing: refused (fail closed).
    let w = W::new("y1-no-deadline", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    w.ledger
        .db()
        .conn
        .execute("UPDATE signoff_requests SET deadline_at = NULL", [])
        .unwrap();
    assert_eq!(
        w.begin(&human("sara"), &op, "so-k1").unwrap_err(),
        ap(ApprovalCode::SignoffMismatch)
    );
}

#[test]
fn y1_a_pre_cap_signoff_exceeding_600_seconds_fails_closed_and_is_never_rewritten() {
    let w = W::new("y1-pre-cap", vec![]);
    signed(&w, "sara").unwrap();
    // A row as the pre-D-043 code could write it: a caller-chosen one-hour lifetime with a
    // consistent challenge (fingerprint and stored expiry), i.e. intact provenance.
    let state = w.ledger.signoff("so-1").unwrap().unwrap();
    let mut fields = state.signoff.fields().clone();
    fields.expires_at = fields.issued_at.plus_seconds(3600);
    let long = writ_broker::approval::Signoff::from_stored(
        &writ_broker::human::LedgerCapability::for_ledger_implementation(),
        fields.clone(),
    )
    .unwrap();
    {
        let db = w.ledger.db();
        db.conn
            .execute(
                "UPDATE signoffs SET expires_at = ?1 WHERE signoff_id = 'so-1'",
                [fields.expires_at.to_string()],
            )
            .unwrap();
        db.conn
            .execute(
                "UPDATE challenges SET context_fingerprint = ?1, signoff_expires_at = ?2 \
                 WHERE challenge_id = ?3",
                (
                    long.fingerprint().unwrap().as_str(),
                    fields.expires_at.to_string(),
                    &fields.challenge_id,
                ),
            )
            .unwrap();
    }
    // Unexpired at 11:05, but its stored lifetime exceeds the maximum: SIGNOFF_EXPIRED
    // with the diagnostic; nothing consumed, the row kept exactly as stored.
    w.clock.set(at("2026-11-07T11:05:00Z"));
    let refused = w.promote(&accept("k1", 1, "acc-1")).unwrap_err();
    assert_eq!(refused, ap(ApprovalCode::SignoffLifetimeExceeded));
    assert_eq!(refused.code(), "SIGNOFF_EXPIRED");
    assert_eq!(
        refused.diagnostic(),
        Some("signoff: exceeds maximum lifetime")
    );
    untouched(&w, "k1");
    let after = w.ledger.signoff("so-1").unwrap().unwrap();
    assert_eq!(after.signoff, long);
    assert!(!after.consumed);
}

#[test]
fn y1_the_signoff_page_displays_exactly_the_expiry_the_begin_fixes() {
    // The approval page (W-F): `pending_signoff` builds the binding from stored state;
    // `ceremony_context` computes the effective expiry as a begin at that trusted time; the
    // page pins it as the requested expiry; a begin later fixes exactly it.
    let w = W::new("y1-page", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    let observed = |w: &W| {
        let mut l: &SqliteLedger = &w.ledger;
        writ_broker::clock::observe(&w.clock, &mut l).unwrap()
    };
    let pending = w.ledger.pending_signoff_for_tests("so-1").unwrap().unwrap();
    assert_eq!(pending, binding("so-1", "acc-1", 1));
    let viewed = w
        .ledger
        .ceremony_context_for_tests(&signoff_op(pending.clone(), vec![]), observed(&w))
        .unwrap()
        .unwrap();
    let shown = viewed
        .context
        .get("expires_at")
        .and_then(Value::as_str)
        .map(at)
        .unwrap();
    assert_eq!(shown, at("2026-11-07T11:10:00Z"));
    for member in ["excluded", "expires_at"] {
        assert!(viewed.context.get(member).is_some(), "{member}");
    }
    let pinned = signoff_op_until(pending, vec![], Some(shown));
    let displayed = w
        .ledger
        .ceremony_context_for_tests(&pinned, observed(&w))
        .unwrap()
        .unwrap();
    assert_eq!(displayed.binding, viewed.binding);
    // Time passes before the human confirms: the begin fixes the displayed expiry, and the
    // challenge binds the displayed fingerprint.
    w.clock.set(at("2026-11-07T11:04:00Z"));
    let c = w.begin(&human("sara"), &pinned, "so-page").unwrap();
    assert_eq!(
        w.text("SELECT signoff_expires_at FROM challenges WHERE operation = 'signoff'"),
        Some("2026-11-07T11:10:00Z".into())
    );
    assert_eq!(
        w.text("SELECT context_fingerprint FROM challenges WHERE operation = 'signoff'"),
        Some(displayed.binding.context_fingerprint.as_str().to_string())
    );
    // Unpinned, the same later begin would bind another expiry (so the page pins it).
    let later = w
        .ledger
        .ceremony_context_for_tests(
            &signoff_op(binding("so-1", "acc-1", 1), vec![]),
            observed(&w),
        )
        .unwrap()
        .unwrap();
    assert_ne!(
        later.binding.context_fingerprint,
        displayed.binding.context_fingerprint
    );
    w.finish(&human("sara"), &pinned, &c.challenge_id, "so-page")
        .unwrap();
    // Signed: no longer pending.
    assert_eq!(w.ledger.pending_signoff_for_tests("so-1").unwrap(), None);
}

#[test]
fn z3_the_signoff_read_needs_a_read_session_and_signoff_authority_in_scope() {
    // D-044 Z3: the signoff page reads only through `read_record` with an authenticated
    // read session; the read pins the ledger's effective expiry exactly as the page did
    // (Y1), and a begin with the returned operation binds the displayed fingerprint.
    use writ_broker::approval_store::{ReadRefused, ReadTarget, RecordRead, RecordView};
    let w = W::new("z3-signoff-read", vec![]);
    w.request_signoff(&accept("k1", 1, "acc-1")).unwrap();
    let login = |who: &str, page: &str| {
        let op = CeremonyOp::ReadSession {
            subject: human(who),
            page_session: page.into(),
        };
        match w
            .ceremony(&human(who), &op, &format!("login-{who}"))
            .unwrap()
            .result
        {
            CeremonyResult::ReadSessionOpened { session } => session,
            other => panic!("{other:?}"),
        }
    };
    let read = |s, id: &str| {
        w.ledger
            .read_record(&RecordRead {
                session: s,
                target: &ReadTarget::Signoff {
                    signoff_id: id.into(),
                },
                now: w.now(),
            })
            .unwrap()
    };
    let sara = login("sara", "page-sara");
    let carol = login("carol", "page-carol");
    let Ok(RecordView::Ceremony { op, context }) = read(&sara, "so-1") else {
        panic!("sara reads the pending signoff in her scope")
    };
    assert_eq!(
        context.context.get("expires_at").and_then(Value::as_str),
        Some("2026-11-07T11:10:00Z")
    );
    let CeremonyOp::Signoff {
        requested_expires_at,
        ..
    } = &*op
    else {
        panic!("{op:?}")
    };
    assert_eq!(*requested_expires_at, Some(at("2026-11-07T11:10:00Z")));
    // A revoker, an unknown id: the one refusal.
    assert_eq!(read(&carol, "so-1"), Err(ReadRefused));
    assert_eq!(read(&sara, "so-unknown"), Err(ReadRefused));
    // The displayed context is what a later begin binds.
    w.clock.set(at("2026-11-07T11:02:00Z"));
    let c = w.begin(&human("sara"), &op, "so-read").unwrap();
    assert_eq!(
        w.text("SELECT context_fingerprint FROM challenges WHERE operation = 'signoff'"),
        Some(context.binding.context_fingerprint.as_str().to_string())
    );
    w.finish(&human("sara"), &op, &c.challenge_id, "so-read")
        .unwrap();
    // Signed: no longer pending, so no longer readable as a pending signoff.
    assert_eq!(read(&sara, "so-1"), Err(ReadRefused));
}

#[test]
fn authenticated_signoff_covers_all_source_requests_at_issue_and_consumption() {
    exercise_authenticated_signoff(SignoffChange::None);
}

#[test]
fn closing_an_ancestor_after_signing_preserves_only_the_committed_ceremony() {
    exercise_authenticated_signoff(SignoffChange::CloseAncestor);
}

#[test]
fn registering_a_new_authenticated_source_after_signing_refuses_consumption() {
    exercise_authenticated_signoff(SignoffChange::AddSource);
}

#[test]
fn a_separately_keyed_presenter_can_consume_the_verified_contributors_signoff() {
    exercise_authenticated_signoff(SignoffChange::SeparatePresenter);
}

enum SignoffChange {
    SeparatePresenter,
    None,
    CloseAncestor,
    AddSource,
}

fn exercise_authenticated_signoff(change: SignoffChange) {
    use crate::delegation::lifecycle::{Row, Transition};
    use crate::delegation::{SessionBinding, SessionRef, SessionScope};
    use crate::delegation_authority::{
        Authority, CeremonyProof, Evidence, Head, Preparation, SignoffProofs,
    };
    use writ_broker::ingress::Seal;
    use writ_broker::keys::{
        IngressKey, KeyId, KeyPurpose, KeyRegistry, KeyValidity, Material, MemoryKeySource,
    };

    let case = match change {
        SignoffChange::SeparatePresenter => "signed-source-independent-presenter",
        SignoffChange::None => "signed-sources",
        SignoffChange::CloseAncestor => "signed-source-closed",
        SignoffChange::AddSource => "signed-source-added",
    };
    let mut w = W::new(case, vec![]);
    let mut ledger = &w.ledger;
    let writer = KeyId::parse("ingress/lifecycle").unwrap();
    let adapter = KeyId::parse("ingress/host").unwrap();
    let independent = KeyId::parse("ingress/second-host").unwrap();
    let scope = SessionScope {
        tenant: T,
        project: P,
    };
    let now = w.now();
    let mut keys = MemoryKeySource::new(60);
    for (id, byte) in [(&writer, 1), (&adapter, 2), (&independent, 3)] {
        let material = Material::new(KeyPurpose::Ingress, vec![byte; 32]).unwrap();
        ledger
            .admit(id, KeyPurpose::Ingress, material.digest())
            .unwrap();
        keys.insert(
            id.clone(),
            material,
            KeyValidity::new(now.at().plus_seconds(-1200), now.at().plus_seconds(1200)).unwrap(),
        );
    }
    let ledger_id = ledger.ledger_id().as_str().to_owned();
    let auth = Authority {
        ledger: &ledger_id,
        issuer: "lifecycle",
        realm: ADAPTER,
        generation: 1,
        scope,
        key: &writer,
        ingress_key: &adapter,
    };
    let sign = |v: &Value| {
        Seal::create_keyed(
            v,
            auth.issuer,
            &writer,
            &IngressKey::from_bytes(vec![1; 32]).unwrap(),
        )
        .unwrap()
        .to_value()
    };
    let mut head = Head {
        revision: 0,
        history: auth.empty_history().unwrap(),
    };
    ledger
        .db()
        .conn
        .execute(
            "INSERT INTO delegation_authorities VALUES (?1,?2,?3,'lifecycle',?4,1,?5,?6,0,?7)",
            rusqlite::params![
                T,
                P,
                auth.ledger,
                ADAPTER,
                writer.as_str(),
                adapter.as_str(),
                head.history.as_str()
            ],
        )
        .unwrap();
    let root = SessionBinding {
        scope,
        session: SessionRef {
            id: "upstream",
            generation: 1,
        },
        principal: "agent:upstream",
        agent: "parent",
    };
    let child = SessionBinding {
        scope,
        session: SessionRef {
            id: "session-1",
            generation: 1,
        },
        principal: "agent:session-1",
        agent: "child",
    };
    for transition in [
        Transition::Open {
            binding: root,
            parent: None,
        },
        Transition::Open {
            binding: child,
            parent: Some(root.session),
        },
    ] {
        let row = Row {
            scope,
            revision: head.revision + 1,
            transition,
        };
        let next = Head {
            revision: row.revision,
            history: auth.next_history(&head, row).unwrap(),
        };
        head = ledger
            .record_session_event(
                &auth,
                &keys,
                &now,
                &head,
                row,
                &sign(&auth.head_document(&next).unwrap()),
            )
            .unwrap()
            .unwrap();
    }
    let head_seal = sign(&auth.head_document(&head).unwrap());
    let mut documents = Vec::new();
    for (key, connection, effect) in [
        ("source-root", root, false),
        ("source-child", child, false),
        ("file-write", child, true),
        ("late-source", child, false),
    ] {
        let base = if effect {
            set(
                &super::grant_tests::file_write(key),
                &["principal", "id"],
                json::s(connection.principal),
            )
        } else {
            accept_as(key, 1, "acc-1", connection.principal)
        };
        let raw = set(&base, &["session_id"], json::s(connection.session.id));
        let prepared = ledger
            .prepare_session_request(
                &auth,
                &keys,
                &now,
                Preparation {
                    connection,
                    current: &head,
                    head_seal: &head_seal,
                    base: raw,
                },
                std::time::Duration::from_secs(30),
            )
            .unwrap()
            .unwrap();
        let signature = sign(&prepared.attestation);
        documents.push((prepared, signature, connection));
    }
    let evidence: Vec<_> = documents
        .iter()
        .map(|(p, signature, c)| Evidence {
            connection: *c,
            members: p.envelope.get("members").unwrap(),
            request: p.envelope.get("action_request").unwrap(),
            current: &head,
            head_seal: &head_seal,
            request_seal: signature,
            ingress_seal: &p.ingress_seal,
        })
        .collect();
    let sources: Vec<_> = evidence
        .iter()
        .map(|e| CeremonyProof {
            authority: &auth,
            keys: &keys,
            evidence: e,
        })
        .collect();
    let broker = w.broker();
    let trust = w.trust();
    assert_eq!(
        broker.request_delegated_signoff(&trust, &sources[2]),
        Err(Refusal::RequestScopeMismatch)
    );
    assert_eq!(w.count("SELECT count(*) FROM signoff_requests"), 0);
    assert_eq!(w.count("SELECT count(*) FROM grant_uses"), 0);
    untouched(&w, "file-write");
    for source in &sources[..2] {
        assert_eq!(
            broker.request_delegated_signoff(&trust, source).unwrap(),
            vec!["so-1"]
        );
    }
    let groups = [SignoffProofs {
        signoff_id: "so-1",
        sources: &sources[..2],
    }];
    let incomplete = SignoffProofs {
        signoff_id: "so-1",
        sources: &sources[..1],
    };
    let signer = human("sara");
    let op = signoff_op(binding("so-1", "acc-1", 1), vec![]);
    let begin = CeremonyBegin {
        op: &op,
        subject: &signer,
        idempotency_key: "sign",
        now,
    };
    for member in [root.principal, root.agent, child.principal, child.agent] {
        let args = (&signer.issuer, &signer.subject, ADAPTER, member);
        ledger
            .db()
            .conn
            .execute("INSERT INTO enrollment_links VALUES(?1,?2,?3,?4)", args)
            .unwrap();
        assert!(matches!(
            ledger.begin_delegated_signoff(&begin, &groups[0]).unwrap(),
            Err(Refusal::Approval(ApprovalCode::SeparationViolated))
        ));
        ledger.db().conn.execute(
            "DELETE FROM enrollment_links WHERE issuer=?1 AND subject=?2 AND linked_issuer=?3 AND linked_subject=?4", args,
        ).unwrap();
    }
    assert!(ledger.begin_ceremony(&begin).unwrap().is_err());
    assert!(ledger
        .begin_delegated_signoff(&begin, &incomplete)
        .unwrap()
        .is_err());
    for (key, proofs, response) in [
        ("missing-source", &incomplete, b"ok:cred-sara".as_slice()),
        ("invalid-authenticator", &groups[0], b"wrong".as_slice()),
    ] {
        let (issued, _) = ledger
            .begin_delegated_signoff(
                &CeremonyBegin {
                    idempotency_key: key,
                    ..begin
                },
                &groups[0],
            )
            .unwrap()
            .unwrap();
        let finish = CeremonyFinish {
            op: &op,
            challenge_id: &issued.challenge_id,
            response,
            idempotency_key: key,
            now,
        };
        assert!(ledger
            .finish_delegated_signoff(&finish, proofs)
            .unwrap()
            .is_err());
        assert_eq!(w.count("SELECT count(*) FROM signoffs"), 0);
    }
    let (issued, display) = ledger
        .begin_delegated_signoff(&begin, &groups[0])
        .unwrap()
        .unwrap();
    let displayed = display
        .get("excluded")
        .unwrap()
        .get("delegation_chain")
        .unwrap()
        .get("sources")
        .unwrap()
        .as_obj()
        .unwrap();
    assert_eq!(displayed.len(), 2);
    let stored_fingerprint: String = ledger
        .db()
        .conn
        .query_row(
            "SELECT context_fingerprint FROM challenges WHERE challenge_id=?1",
            [&issued.challenge_id],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(
        stored_fingerprint,
        writ_broker::approval::context_fingerprint(&display)
            .unwrap()
            .as_str()
    );
    for (prepared, _, _) in &documents[..2] {
        assert!(displayed.contains_key(
            prepared
                .attestation
                .get("request")
                .unwrap()
                .as_str()
                .unwrap()
        ));
    }
    let finish = CeremonyFinish {
        op: &op,
        challenge_id: &issued.challenge_id,
        response: b"ok:cred-sara",
        idempotency_key: "sign",
        now,
    };
    let signed = ledger
        .finish_delegated_signoff(&finish, &groups[0])
        .unwrap()
        .unwrap();
    assert_eq!(
        display,
        ledger.signoff("so-1").unwrap().unwrap().signoff.context()
    );
    match change {
        SignoffChange::CloseAncestor => {
            let row = Row {
                scope,
                revision: head.revision + 1,
                transition: Transition::Close(root.session),
            };
            let next = Head {
                revision: row.revision,
                history: auth.next_history(&head, row).unwrap(),
            };
            ledger
                .record_session_event(
                    &auth,
                    &keys,
                    &now,
                    &head,
                    row,
                    &sign(&auth.head_document(&next).unwrap()),
                )
                .unwrap()
                .unwrap();
            assert!(broker
                .promote_delegated(&trust, &sources[1], &groups, None)
                .result
                .is_err());
            untouched(&w, "source-child");
            assert!(ledger
                .finish_delegated_signoff(&finish, &incomplete)
                .unwrap()
                .is_err());
            w.reopen();
            let replay = w
                .ledger
                .finish_delegated_signoff(&finish, &groups[0])
                .unwrap()
                .unwrap();
            assert!(replay.replayed);
            assert_eq!(replay.result, signed.result);
            assert_eq!(replay.ledger_seq, signed.ledger_seq);
            return;
        }
        SignoffChange::AddSource => {
            broker
                .request_delegated_signoff(&trust, &sources[3])
                .unwrap();
            let all = [&sources[0], &sources[1], &sources[3]].map(|p| CeremonyProof {
                authority: p.authority,
                keys: p.keys,
                evidence: p.evidence,
            });
            let changed = [SignoffProofs {
                signoff_id: "so-1",
                sources: &all,
            }];
            for supplied in [&groups[..], &changed] {
                assert!(broker
                    .promote_delegated(&trust, &sources[1], supplied, None)
                    .result
                    .is_err());
            }
            untouched(&w, "source-child");
            return;
        }
        SignoffChange::SeparatePresenter => {
            let raw = accept_as("independent-presenter", 1, "acc-1", "peer-review");
            let historic = verify(&raw);
            assert!(broker
                .promote_with_signoff_lineages(&trust, &historic, &groups, None)
                .result
                .is_err());
            let realm = "second-host";
            let raw = set(&raw, &["principal", "verified_by"], json::s(realm));
            let signature = Seal::create_keyed(
                &raw,
                realm,
                &independent,
                &IngressKey::from_bytes(vec![3; 32]).unwrap(),
            )
            .unwrap()
            .to_value();
            let mut bindings = writ_broker::ingress::IngressBindings::new();
            assert!(bindings.bind(realm, independent.clone()));
            let verified = writ_broker::ingress::verify_ingress_keyed(
                &raw,
                Some(&signature),
                &keys,
                &bindings,
                now.at(),
            )
            .unwrap();
            assert!(broker
                .promote_with_signoff_lineages(&trust, &verified, &groups, None)
                .result
                .is_err());
            let fixture = parse(include_str!(
                "../../../m1/fixtures/transition/m1-transition.bundle.json"
            ));
            let configured = set(
                &fixture,
                &["trusted_principal_issuers"],
                Value::Arr(vec![json::s(ADAPTER), json::s(realm)]),
            );
            w.active
                .activate(PolicyState::loaded(load_bundle(&configured).unwrap()));
            let promotion = broker.promote_with_signoff_lineages(&trust, &verified, &groups, None);
            assert_eq!(promotion.result, Ok(committed(2)));
            assert!(ledger.signoff("so-1").unwrap().unwrap().consumed);
            return;
        }
        SignoffChange::None => {}
    }
    assert!(broker
        .promote_delegated(&trust, &sources[1], &[], None)
        .result
        .is_err());
    ledger
        .db()
        .conn
        .execute(
            "INSERT INTO enrollment_links VALUES(?1,?2,?3,'parent')",
            (&signer.issuer, &signer.subject, ADAPTER),
        )
        .unwrap();
    assert!(broker
        .promote_delegated(&trust, &sources[1], &groups, None)
        .result
        .is_err());
    assert!(!ledger.signoff("so-1").unwrap().unwrap().consumed);
    ledger.db().conn.execute(
        "DELETE FROM enrollment_links WHERE issuer=?1 AND subject=?2 AND linked_issuer=?3 AND linked_subject='parent'",
        (&signer.issuer, &signer.subject, ADAPTER)
    ).unwrap();
    assert_eq!(
        broker
            .promote_delegated(&trust, &sources[1], &groups, None)
            .result,
        Ok(committed(2))
    );
    assert!(ledger.signoff("so-1").unwrap().unwrap().consumed);
    assert_eq!(
        w.count("SELECT count(*) FROM consumed_records WHERE acceptance_record_id='acc-1'"),
        1
    );
}
