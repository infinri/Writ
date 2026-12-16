//! Exercise ordinary grant construction and consumption at the exact protected transition.
use super::*;
use writ_broker::{
    approval::{ApprovalStatus, ChallengeOperation},
    approval_store::RequestRecorded,
    grants::GrantService,
    human::SubjectId,
    ingress::verify_ingress_keyed,
    store::StoreError,
    writ_kernel::contracts::StateRevision,
};

#[allow(clippy::too_many_arguments)]
pub(super) fn exercise<F: Fn(&str, &str) -> Result<(), StoreError> + Sync>(
    file: &str,
    workflow: &str,
    protected: bool,
    ledger: &PostgresLedger,
    target: &PostgresEffectAdapter<F>,
    active: &ActivePolicy,
    clock: &FixedClock,
    keys: &MemoryKeySource,
    bindings: &IngressBindings,
    m4: &writ_ledger_postgres::M4PostgresAuthority<FixedClock>,
    now: Timestamp,
) {
    let path = std::path::PathBuf::from(std::env::var("WRIT_PROMOTION_INPUT").unwrap())
        .with_file_name(file);
    let sources = Sources {
        input: json::parse(&std::fs::read(path).unwrap()).unwrap(),
        admitted: AtomicBool::new(true),
    };
    let selection = FixtureSelection::new(&sources);
    let worker = PostgresWorker::new(ledger, target, active, clock, keys, bindings)
        .unwrap()
        .with_promotion_sources(&sources, &sources, &sources, &sources, &selection);
    let request = sources.input.get("request").unwrap();
    let seal = Seal::create_keyed(
        request,
        "writ-host-adapter:fixture",
        &KeyId::parse("ingress/promotion").unwrap(),
        &IngressKey::from_bytes(vec![17; 32]).unwrap(),
    )
    .unwrap()
    .to_value();
    let promote = |label| worker.promote(request, &seal, label).unwrap().result;
    assert_eq!(promote(None).unwrap_err().code(), "APPROVAL_REQUIRED");
    let verified = verify_ingress_keyed(request, Some(&seal), keys, bindings, now).unwrap();
    let observed = GrantService::new(active, clock, ledger).observe().unwrap();
    let hold = active.shared();
    let inputs = hold.trusted_inputs(StateRevision::new(0).unwrap());
    let decision = writ_broker::authorize::authorize(&verified, &inputs, &observed).unwrap();
    let display = writ_broker::approval_store::approval_request_for(&decision, observed).unwrap();
    assert_eq!(
        ledger.record_approval_request(&display).unwrap(),
        RequestRecorded::Exists(ApprovalStatus::Pending)
    );
    drop(hold);
    let op = ChallengeOperation::Approve;
    let issued = m4
        .begin(
            &display,
            &SubjectId::new("writ-local", "promo-reviewer"),
            op,
            workflow,
        )
        .unwrap()
        .unwrap();
    let label = m4
        .finish(
            &display,
            op,
            &issued.challenge_id,
            workflow,
            b"ok:promotion-passkey",
        )
        .unwrap()
        .unwrap()
        .unwrap();
    let unknown = writ_broker::grants::GrantLabel::new("approval/absent").unwrap();
    assert_eq!(promote(Some(&unknown)).unwrap_err().code(), "GRANT_UNKNOWN");
    if protected {
        sources.admitted.store(false, Ordering::SeqCst);
        assert_eq!(
            promote(Some(&label)).unwrap_err().code(),
            "ACCEPTANCE_EVIDENCE_UNAVAILABLE"
        );
        sources.admitted.store(true, Ordering::SeqCst);
    }
    assert_eq!(
        promote(Some(&label)),
        Ok(PromotionOutcome::Committed {
            revision: 1,
            receipt_id: format!("promotion:{workflow}:1")
        })
    );
    assert_eq!(
        promote(Some(&label)),
        Ok(PromotionOutcome::Replayed {
            revision: 1,
            receipt_id: format!("promotion:{workflow}:1")
        })
    );
    let target = writ_broker::approval::RevocationTarget::Grant(label.as_str().to_owned());
    assert_eq!(
        m4.begin_revocation(
            &SubjectId::new("writ-local", "promo-reviewer"),
            &target,
            "withdraw own grant",
            "withdraw-used",
        )
        .unwrap()
        .err(),
        Some(writ_broker::approval::ApprovalCode::PermissionMissing)
    );
}
