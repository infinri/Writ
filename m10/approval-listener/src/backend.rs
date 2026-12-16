//! Browser adapter for the one admitted M4 login.
use writ_approval::backend::{Backend, Unavailable};
use writ_broker::approval::ApprovalCode;
use writ_broker::approval_store::{
    CeremonyOp, CeremonyOutcome, IssuedChallenge, OperatorSession, ReadRefused, ReadSession,
    ReadTarget, RecordView,
};
use writ_broker::clock::EffectiveClock;
use writ_broker::human::{SubjectId, VerifiedRegistration};
use writ_broker::refusal::Refusal;
use writ_broker::store::TxFailure;
use writ_ledger_postgres::M4PostgresAuthority;

pub(crate) struct Page<C>(pub(crate) M4PostgresAuthority<C>);

type Response<T> = Result<Result<T, Refusal>, Unavailable>;

// postgres::Client owns a private Tokio runtime. Executing its synchronous
// operations on the HTTP runtime would nest runtimes and panic.
fn database<T: Send>(op: impl FnOnce() -> Result<T, TxFailure> + Send) -> Result<T, Unavailable> {
    std::thread::scope(|scope| {
        std::thread::Builder::new()
            .name("writ-m4-postgres".into())
            .spawn_scoped(scope, op)
            .map_err(|_| Unavailable)?
            .join()
            .map_err(|_| Unavailable)?
            .map_err(|_| Unavailable)
    })
}

fn ceremony<T: Send>(
    answer: impl FnOnce() -> Result<Result<T, ApprovalCode>, TxFailure> + Send,
) -> Response<T> {
    database(answer).map(|r| r.map_err(Refusal::Approval))
}

impl<C: EffectiveClock + Send + Sync> Backend for Page<C> {
    fn read(
        &self,
        session: &ReadSession,
        target: &ReadTarget,
    ) -> Result<Result<RecordView, ReadRefused>, Unavailable> {
        database(|| self.0.read_record(session, target))
    }

    fn begin(&self, op: &CeremonyOp, subject: &SubjectId, key: &str) -> Response<IssuedChallenge> {
        match op {
            CeremonyOp::ReadSession {
                subject: expected,
                page_session,
            } if subject == expected => {
                ceremony(|| self.0.begin_read_session(subject, page_session, key))
            }
            _ => Ok(Err(Refusal::Approval(ApprovalCode::PermissionMissing))),
        }
    }

    fn begin_displayed(
        &self,
        op: &CeremonyOp,
        subject: &SubjectId,
        key: &str,
        fingerprint: &str,
    ) -> Response<IssuedChallenge> {
        match op {
            CeremonyOp::Approve { request_id } | CeremonyOp::Deny { request_id } => {
                ceremony(|| {
                    self.0.begin_displayed_decision(
                        request_id,
                        subject,
                        op.operation(),
                        key,
                        fingerprint,
                    )
                })
            }
            CeremonyOp::Revoke { target, reason } => ceremony(|| {
                self.0
                    .begin_displayed_revocation(subject, target, reason, key, fingerprint)
            }),
            CeremonyOp::Signoff { .. } => {
                ceremony(|| self.0.begin_signoff(op, subject, key, fingerprint))
            }
            _ => Ok(Err(Refusal::Approval(ApprovalCode::PermissionMissing))),
        }
    }

    fn finish(
        &self,
        op: &CeremonyOp,
        ch: &str,
        response: &[u8],
        key: &str,
    ) -> Response<CeremonyOutcome> {
        match op {
            CeremonyOp::ReadSession {
                subject,
                page_session,
            } => ceremony(|| {
                self.0
                    .finish_read_session(subject, page_session, ch, key, response)
            }),
            CeremonyOp::Approve { request_id } | CeremonyOp::Deny { request_id } => {
                ceremony(|| {
                    self.0
                        .finish_displayed_decision(request_id, op.operation(), ch, key, response)
                })
            }
            CeremonyOp::Revoke { target, reason } => ceremony(|| {
                self.0
                    .finish_displayed_revocation(target, reason, ch, key, response)
            }),
            CeremonyOp::Signoff { binding, .. } => ceremony(|| {
                self.0
                    .finish_signoff(&binding.signoff_id, ch, key, response)
            }),
            _ => Ok(Err(Refusal::Approval(ApprovalCode::PermissionMissing))),
        }
    }

    fn credential_id_lengths(&self) -> Result<Vec<usize>, Unavailable> {
        database(|| self.0.m4_credential_id_lengths())
    }

    fn finish_registration(
        &self,
        _registration_id: &str,
        _response: &[u8],
        _operator: &OperatorSession,
    ) -> Response<VerifiedRegistration> {
        Ok(Err(Refusal::Approval(ApprovalCode::EnrollmentUnsupported)))
    }
}
