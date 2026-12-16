//! The M4 process is the only holder of this connection's admitted login.
//! Passkeys and challenge state stay behind its configured channel. Ordinary
//! broker, migration, OIDC verifier and effect logins cannot issue grants.

mod delegated;
use delegated::Review;
pub use delegated::{SessionReviewSource, SessionSignatures};
mod read_session;
mod revocation;
pub(super) mod signoff;

use postgres::types::ToSql;
use postgres::{Row, Transaction};
use writ_broker::approval::{
    decide, ApprovalCode, ApprovalRequest, ApprovalStatus, Challenge, ChallengeOperation,
    ChallengeRefusal, NewChallenge,
};
use writ_broker::approval_store::{
    approval_binding, CeremonyOutcome, CeremonyResult, IssuedChallenge, APPROVAL_GRANT_TTL_SECONDS,
};
use writ_broker::clock::{observe, timestamp_from_parts, EffectiveClock};
use writ_broker::grants::{approval_grant_label, GrantLabel, NewGrant};
use writ_broker::human::{
    ActiveCredentials, Actor, ApprovalChannel, CeremonyState, CredentialStatus, EnrollmentRecord,
    LedgerCapability, Permission, PrincipalKind, RoleAssignment, StoredCredential, SubjectId,
    SubjectRecord, SubjectStatus, VerifierError,
};
use writ_broker::store::{StoreError, Timestamp, TxFailure, TxStage};
use writ_broker::writ_kernel::json::{canonical, Digest};

use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};

const CATEGORY: &str = "transaction M4 ceremony";

/// One trusted M4 process, configured once with its private scoped login,
/// channel and effective clock. No operation accepts verifier output.
pub struct M4PostgresAuthority<C> {
    ledger: PostgresLedger,
    channel: ApprovalChannel,
    signoff_sources: Option<std::sync::Arc<dyn super::delegation::SessionSource + Send>>,
    clock: C,
    review_source: Option<std::sync::Arc<dyn SessionReviewSource>>,
}

impl PostgresLedger {
    /// Configure the same M4 verifier and effective clock as the SQLite channel.
    /// Every database operation also requires the deployment-admitted M4 login.
    pub fn with_m4_channel<C: EffectiveClock>(
        self,
        channel: ApprovalChannel,
        clock: C,
    ) -> M4PostgresAuthority<C> {
        M4PostgresAuthority {
            ledger: self,
            signoff_sources: None,
            channel,
            clock,
            review_source: None,
        }
    }
}

enum Failure {
    Storage(StoreError),
    Refused(ApprovalCode),
}
type Checked<T> = Result<T, Failure>;

impl From<postgres::Error> for Failure {
    fn from(error: postgres::Error) -> Self {
        Self::Storage(driver_error(CATEGORY, &error))
    }
}
impl From<ApprovalCode> for Failure {
    fn from(code: ApprovalCode) -> Self {
        Self::Refused(code)
    }
}
impl From<ChallengeRefusal> for Failure {
    fn from(code: ChallengeRefusal) -> Self {
        Self::Refused(ApprovalCode::ChallengeInvalid(code))
    }
}

fn integrity() -> Failure {
    Failure::Storage(unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
}
fn timestamp(text: &str) -> Checked<Timestamp> {
    Timestamp::parse_rfc3339(text).ok_or_else(integrity)
}
type Param<'a> = &'a (dyn ToSql + Sync);

struct Locked<'a, 'tx> {
    capability: LedgerCapability,
    tx: &'a mut Transaction<'tx>,
    scope: [Param<'a>; 5],
    now: Timestamp,
}

impl<'a, 'tx> Locked<'a, 'tx> {
    fn new(tx: &'a mut Transaction<'tx>, scope: [Param<'a>; 5], now: Timestamp) -> Self {
        Self {
            capability: LedgerCapability::for_ledger_implementation(),
            tx,
            scope,
            now,
        }
    }

    fn rows(&mut self, sql: &str, values: &[Param<'_>]) -> Checked<Vec<Row>> {
        let args: Vec<_> = self
            .scope
            .iter()
            .copied()
            .chain(values.iter().copied())
            .collect();
        Ok(self.tx.query(sql, &args)?)
    }

    fn one(&mut self, sql: &str, values: &[Param<'_>]) -> Checked<Row> {
        let args: Vec<_> = self
            .scope
            .iter()
            .copied()
            .chain(values.iter().copied())
            .collect();
        Ok(self.tx.query_one(sql, &args)?)
    }

    fn context(
        &mut self,
        request: &ApprovalRequest,
        channel: &ApprovalChannel,
        session: Option<(&super::delegation::SessionPresenter<'_>, &PostgresLedger)>,
        retained: Option<&SessionSignatures>,
    ) -> Checked<(String, ApprovalStatus)> {
        let signatures = if let Some(input) = retained {
            let fingerprint =
                writ_broker::writ_kernel::json::digest(&input.envelope).map_err(|_| integrity())?;
            if fingerprint.as_str() != request.fields().request_fingerprint
                || request.session_lineage().is_none()
            {
                return Err(ChallengeRefusal::ContextMismatch.into());
            }
            Some((&input.host_seal, &input.issuer_seal))
        } else if let Some((proof, ledger)) = session {
            if request.session_lineage() != Some(&proof.lineage().map_err(Failure::Storage)?) {
                return Err(ChallengeRefusal::ContextMismatch.into());
            }
            let verified = proof
                .authenticate(ledger, self.tx, self.now)
                .map_err(Failure::Storage)?;
            if verified.fingerprint().as_str() != request.fields().request_fingerprint {
                return Err(ChallengeRefusal::ContextMismatch.into());
            }
            Some((proof.host_seal, proof.issuer_seal))
        } else {
            None
        };
        let mut rows = if let Some((host, issuer)) = signatures {
            let sha = |v: &writ_broker::writ_kernel::json::Value| {
                writ_broker::writ_kernel::json::digest(v).map_err(|_| integrity())
            };
            self.rows(
                "SELECT * FROM writ_ledger.session_approval_context($1,$2,$3,$4,$5,$6,$7,$8)",
                &[
                    &request.request_id(),
                    &sha(host)?.as_str(),
                    &sha(issuer)?.as_str(),
                ],
            )?
        } else {
            if request.session_lineage().is_some() {
                return Err(ChallengeRefusal::ContextMismatch.into());
            }
            self.rows(
                "SELECT * FROM writ_ledger.m4_context($1,$2,$3,$4,$5,$6)",
                &[&request.request_id()],
            )?
        };
        let row = rows.pop().ok_or(ApprovalCode::RequestUnknown)?;
        let exact = canonical(request.context()).map_err(|_| integrity())?;
        if row.try_get::<_, &str>("context")? != exact
            || request.recovery_kernel_reference().is_some()
        {
            return Err(ChallengeRefusal::ContextMismatch.into());
        }
        if row.try_get::<_, &str>("rp_id")? != channel.relying_party().rp_id
            || row.try_get::<_, &str>("origin")? != channel.relying_party().origin
            || row.try_get::<_, &str>("channel")? != channel.channel()
        {
            return Err(ChallengeRefusal::ChannelMismatch.into());
        }
        // A concurrent, later clock observation must not be ignored.
        let ns: i32 = row.try_get("now_ns")?;
        let floor = timestamp_from_parts(
            row.try_get("now_s")?,
            ns.try_into().map_err(|_| integrity())?,
        )
        .ok_or_else(integrity)?;
        self.now = self.now.max(floor);
        let status = ApprovalStatus::parse(row.try_get("status")?).ok_or_else(integrity)?;
        Ok((row.try_get("new_id")?, status))
    }

    fn actor(&mut self, request: &ApprovalRequest, subject: &SubjectId) -> Checked<AdmittedHuman> {
        let rows = self.rows(
            "SELECT * FROM writ_ledger.m4_actor($1,$2,$3,$4,$5,$6,$7)",
            &[&subject.issuer, &subject.subject],
        )?;
        let fields = request.fields();
        let actor = self.admitted_actor(
            &rows,
            subject,
            &fields.tenant_id,
            &fields.project_id,
            Permission::Approver,
        )?;
        request.check_reviewer(subject, Some(&actor.enrollment))?;
        Ok(actor)
    }

    fn admitted_actor(
        &self,
        rows: &[Row],
        subject: &SubjectId,
        tenant: &str,
        project: &str,
        permission: Permission,
    ) -> Checked<AdmittedHuman> {
        let first = rows.first().ok_or(ApprovalCode::PermissionMissing)?;
        let record = SubjectRecord {
            subject: subject.clone(),
            kind: PrincipalKind::Human,
            status: SubjectStatus::Active,
        };
        let by = SubjectId::new(
            first.try_get("enrolled_by_issuer")?,
            first.try_get("enrolled_by_subject")?,
        );
        let at = timestamp(first.try_get("enrolled_at")?)?;
        let issuers: Vec<String> = first.try_get("linked_issuers")?;
        let subjects: Vec<String> = first.try_get("linked_subjects")?;
        if issuers.len() != subjects.len() || at > self.now {
            return Err(integrity());
        }
        let links = issuers
            .into_iter()
            .zip(subjects)
            .map(|(issuer, subject)| SubjectId { issuer, subject })
            .collect();
        let enrollment =
            EnrollmentRecord::new(&self.capability, subject.clone(), links, at, by.clone())
                .map_err(|_| integrity())?;
        let assignment = RoleAssignment {
            assignment_id: first.try_get("assignment")?,
            subject: subject.clone(),
            kind: PrincipalKind::Human,
            permission,
            tenant_id: tenant.into(),
            project_id: project.into(),
            granted_at: timestamp(first.try_get("granted_at")?)?,
            revoked_at: None,
        };
        let stored = rows
            .iter()
            .map(|row| {
                Ok(StoredCredential {
                    credential_id: row.try_get("credential")?,
                    subject: subject.clone(),
                    public_material: row.try_get("material")?,
                    status: CredentialStatus::Active,
                    enrolled_at: at,
                    enrolled_by: by.clone(),
                })
            })
            .collect::<Checked<Vec<_>>>()?;
        let credentials = ActiveCredentials::select(
            &record,
            stored,
            std::slice::from_ref(&assignment),
            permission,
            tenant,
            project,
            self.now,
        )?;
        Ok(AdmittedHuman {
            record,
            enrollment,
            assignment,
            credentials,
        })
    }
}

struct AdmittedHuman {
    record: SubjectRecord,
    enrollment: EnrollmentRecord,
    assignment: RoleAssignment,
    credentials: ActiveCredentials,
}

impl<C: EffectiveClock> M4PostgresAuthority<C> {
    /// Re-observe after the human verifier returns. The scope floor and any
    /// fresh authorization or deadline refusal commit in the same transaction.
    fn final_ceremony_time(&self, locked: &mut Locked<'_, '_>) -> Checked<Timestamp> {
        let now = self
            .clock
            .read()
            .map_err(|_| Failure::Storage(unavailable(CATEGORY, "TIME_UNAVAILABLE")))?
            .effective;
        if now < locked.now {
            return Err(Failure::Storage(unavailable(CATEGORY, "TIME_UNAVAILABLE")));
        }
        let ns = now.subsec_nanos() as i32;
        let row = locked.one(
            "SELECT epoch,floor_s,floor_ns FROM writ_ledger.raise_floor($1,$2,$3,$4,$5,$6,$7)",
            &[&now.unix_seconds(), &ns],
        )?;
        self.ledger
            .verify_epoch(row.try_get("epoch")?)
            .map_err(Failure::Storage)?;
        if (
            row.try_get::<_, i64>("floor_s")?,
            row.try_get::<_, i32>("floor_ns")?,
        ) != (now.unix_seconds(), ns)
        {
            return Err(integrity());
        }
        locked.now = now;
        Ok(now)
    }

    fn ceremony<T>(
        &self,
        challenge: Option<&str>,
        work: impl FnOnce(&mut Locked<'_, '_>) -> Checked<Finish<T>>,
    ) -> Result<Result<T, ApprovalCode>, TxFailure> {
        self.ceremony_with_refusal(
            challenge,
            "SELECT writ_ledger.m4_refuse($1,$2,$3,$4,$5,$6,$7,$8)",
            work,
        )
    }

    fn ceremony_with_refusal<T>(
        &self,
        challenge: Option<&str>,
        refusal: &'static str,
        work: impl FnOnce(&mut Locked<'_, '_>) -> Checked<Finish<T>>,
    ) -> Result<Result<T, ApprovalCode>, TxFailure> {
        self.authority_transaction(Some((challenge, refusal)), work)
    }

    fn authority_transaction<T>(
        &self,
        refusal_log: Option<(Option<&str>, &'static str)>,
        work: impl FnOnce(&mut Locked<'_, '_>) -> Checked<Finish<T>>,
    ) -> Result<Result<T, ApprovalCode>, TxFailure> {
        let now = observe(&self.clock, &mut &self.ledger)
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "TIME_UNAVAILABLE")))?
            .at();
        let mut client = self.ledger.client.begin_session(CATEGORY)?;
        let epoch = Some(self.ledger.epoch);
        let scope = self.ledger.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let mut locked = Locked::new(tx, scope, now);
            match work(&mut locked) {
                Ok(Finish::Commit(value)) => Ok(Finish::Commit(Ok(value))),
                Ok(Finish::Rollback(value)) => Ok(Finish::Rollback(Ok(value))),
                Err(Failure::Storage(error)) => Err(error),
                Err(Failure::Refused(code)) => {
                    let Some((challenge, refusal)) = refusal_log else {
                        return Ok(Finish::Rollback(Err(code)));
                    };
                    let burn = !matches!(
                        code,
                        ApprovalCode::AssertionInvalid(VerifierError::Unavailable)
                            | ApprovalCode::ChallengeInvalid(ChallengeRefusal::Expired)
                    );
                    let target = if burn { challenge } else { None };
                    let args = [
                        scope[0],
                        scope[1],
                        scope[2],
                        scope[3],
                        scope[4],
                        &target,
                        &code.code(),
                        &locked.now.to_string(),
                    ];
                    locked
                        .tx
                        .query_one(refusal, &args)
                        .map_err(|e| driver_error(CATEGORY, &e))?;
                    Ok(Finish::Commit(Err(code)))
                }
            }
        })
    }

    /// Issue a server-held challenge for the exact displayed, stored request.
    pub fn begin(
        &self,
        request: &ApprovalRequest,
        subject: &SubjectId,
        operation: ChallengeOperation,
        key: &str,
    ) -> Result<Result<IssuedChallenge, ApprovalCode>, TxFailure> {
        self.review(request.request_id(), |review| {
            self.ceremony(None, |locked| {
                self.issue_decision(locked, request, subject, operation, key, review)
            })
        })
    }

    /// Begin the decision for the fingerprint the authenticated page displayed.
    pub fn begin_displayed_decision(
        &self,
        id: &str,
        subject: &SubjectId,
        operation: ChallengeOperation,
        key: &str,
        fingerprint: &str,
    ) -> Result<Result<IssuedChallenge, ApprovalCode>, TxFailure> {
        self.review(id, |review| {
            self.ceremony(None, |locked| {
                let (request, _) = self.stored_request(locked, id)?;
                if request.fingerprint().as_str() != fingerprint {
                    return Err(ChallengeRefusal::ContextMismatch.into());
                }
                self.issue_decision(locked, &request, subject, operation, key, review)
            })
        })
    }

    fn issue_decision(
        &self,
        locked: &mut Locked<'_, '_>,
        request: &ApprovalRequest,
        subject: &SubjectId,
        operation: ChallengeOperation,
        key: &str,
        review: Review<'_>,
    ) -> Checked<Finish<IssuedChallenge>> {
        const ISSUE: &str = "SELECT writ_ledger.m4_issue($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)";
        operation
            .approval_verdict()
            .ok_or(ChallengeRefusal::OperationMismatch)?;
        let (id, status) = locked.context(
            request,
            &self.channel,
            review.proof.map(|p| (p, &self.ledger)),
            None,
        )?;
        if status == ApprovalStatus::Expired || locked.now >= request.expires_at() {
            return Err(ApprovalCode::RequestExpired.into());
        }
        if status != ApprovalStatus::Pending {
            return Err(ApprovalCode::RequestClosed.into());
        }
        if locked.now < request.fields().created_at {
            return Err(ChallengeRefusal::Malformed.into());
        }
        let actor = locked.actor(request, subject)?;
        let start = self
            .channel
            .begin(subject, &actor.credentials)
            .map_err(ApprovalCode::AssertionInvalid)?;
        if start.challenge_digest != Digest::of_bytes(start.state.as_bytes()) {
            return Err(integrity());
        }
        if let Some(proof) = review.proof {
            self.final_review_time(locked, proof)?;
        }
        let challenge = Challenge::issue(NewChallenge {
            challenge_id: id.clone(),
            challenge_digest: start.challenge_digest.clone(),
            ceremony_state: start.state.clone(),
            subject: subject.clone(),
            allowed_credentials: actor.credentials.ids(),
            binding: approval_binding(request, operation),
            issued_at: locked.now,
            target_expiry: request.expires_at(),
            idempotency_key: key.into(),
        })?;
        locked.one(
            ISSUE,
            &[
                &id,
                &request.request_id(),
                &subject.issuer,
                &subject.subject,
                &actor.assignment.assignment_id,
                &operation.as_str(),
                &request.fingerprint().as_str(),
                &key,
                &actor.credentials.ids(),
                &start.state.as_bytes(),
                &start.challenge_digest.as_str(),
                &challenge.issued_at().to_string(),
                &challenge.expires_at().to_string(),
            ],
        )?;
        Ok(Finish::Commit(IssuedChallenge {
            challenge_id: id,
            client_options: start.client_options,
            expires_at: challenge.expires_at(),
        }))
    }

    /// Finish or recover the exact previously committed ceremony. Returns the
    /// executable label only after durable commit; denial returns None.
    pub fn finish(
        &self,
        request: &ApprovalRequest,
        operation: ChallengeOperation,
        challenge_id: &str,
        key: &str,
        response: &[u8],
    ) -> Result<Result<Option<GrantLabel>, ApprovalCode>, TxFailure> {
        self.review(request.request_id(), |review| {
            self.ceremony(Some(challenge_id), |locked| {
                self.finish_decision(
                    locked,
                    request,
                    operation,
                    challenge_id,
                    key,
                    response,
                    review,
                )
            })
        })
        .map(|result| {
            result.map(|outcome| match outcome.result {
                CeremonyResult::Approved { grant } => Some(grant),
                _ => None,
            })
        })
    }

    /// Finish the decision using the stored request bound to this page challenge.
    pub fn finish_displayed_decision(
        &self,
        id: &str,
        operation: ChallengeOperation,
        challenge_id: &str,
        key: &str,
        response: &[u8],
    ) -> Result<Result<CeremonyOutcome, ApprovalCode>, TxFailure> {
        self.review(id, |review| {
            self.ceremony(Some(challenge_id), |locked| {
                let (request, _) = self.stored_request(locked, id)?;
                self.finish_decision(
                    locked,
                    &request,
                    operation,
                    challenge_id,
                    key,
                    response,
                    review,
                )
            })
        })
    }

    #[allow(clippy::too_many_arguments)]
    fn finish_decision(
        &self,
        locked: &mut Locked<'_, '_>,
        request: &ApprovalRequest,
        operation: ChallengeOperation,
        challenge_id: &str,
        key: &str,
        response: &[u8],
        review: Review<'_>,
    ) -> Checked<Finish<CeremonyOutcome>> {
        let stored = locked
            .rows(
                "SELECT * FROM writ_ledger.m4_read_challenge($1,$2,$3,$4,$5,$6)",
                &[&challenge_id],
            )?
            .pop()
            .ok_or(ChallengeRefusal::Unknown)?;
        let state_status: &str = stored.try_get("status")?;
        if state_status == "refused" {
            return Err(ChallengeRefusal::Consumed.into());
        }
        if request.session_lineage().is_some()
            && review.proof.is_none()
            && state_status != "consumed"
        {
            return Err(Failure::Storage(unavailable(
                CATEGORY,
                "POSTGRES_SESSION_AUTHORITY",
            )));
        }
        let (_, request_status) = locked.context(
            request,
            &self.channel,
            review.proof.map(|p| (p, &self.ledger)),
            review.input.filter(|_| state_status == "consumed"),
        )?;
        let op = ChallengeOperation::parse(stored.try_get("operation")?).ok_or_else(integrity)?;
        if op != operation
            || stored.try_get::<_, &str>("request_id")? != request.request_id()
            || stored.try_get::<_, &str>("context_digest")? != request.fingerprint().as_str()
            || stored.try_get::<_, &str>("key")? != key
        {
            return Err(ChallengeRefusal::BindingMismatch.into());
        }
        if stored.try_get::<_, &str>("rp_id")? != self.channel.relying_party().rp_id
            || stored.try_get::<_, &str>("origin")? != self.channel.relying_party().origin
            || stored.try_get::<_, &str>("channel")? != self.channel.channel()
        {
            return Err(ChallengeRefusal::ChannelMismatch.into());
        }
        let subject = SubjectId::new(stored.try_get("issuer")?, stored.try_get("subject")?);
        let actor = locked.actor(request, &subject)?;
        if stored.try_get::<_, &str>("assignment")? != actor.assignment.assignment_id {
            return Err(ApprovalCode::PermissionMissing.into());
        }
        let state = CeremonyState::from_bytes(stored.try_get("state")?);
        let digest = Digest::of_bytes(state.as_bytes());
        if digest.as_str() != stored.try_get::<_, &str>("state_digest")? {
            return Err(integrity());
        }
        let binding = approval_binding(request, op);
        let challenge = Challenge::issue(NewChallenge {
            challenge_id: challenge_id.into(),
            challenge_digest: digest,
            ceremony_state: state,
            subject: subject.clone(),
            allowed_credentials: stored.try_get("allowed")?,
            binding: binding.clone(),
            issued_at: timestamp(stored.try_get("issued_at")?)?,
            target_expiry: request.expires_at(),
            idempotency_key: key.into(),
        })?;
        if challenge.expires_at() != timestamp(stored.try_get("expires_at")?)? {
            return Err(integrity());
        }
        let assertion = challenge.finish(&self.channel, response, &actor.credentials)?;
        // Re-verification on replay uses the recorded acceptance instant, as
        // a challenge's expiry must not erase a committed decision.
        if state_status == "consumed" {
            let at = timestamp(stored.try_get("decided_at")?)?;
            let prior = assertion.check(&challenge, &binding, key, at)?;
            if prior.credential_id() != stored.try_get::<_, &str>("credential")?
                || request_status.as_str() != op.verdict()
            {
                return Err(ChallengeRefusal::BindingMismatch.into());
            }
            let label = if op == ChallengeOperation::Approve {
                Some(approval_grant_label(request.request_id()).ok_or_else(integrity)?)
            } else {
                None
            };
            return Ok(Finish::Rollback(decision_outcome(
                label,
                stored.try_get("audit_seq")?,
                true,
            )));
        }
        if state_status != "issued"
            || stored.try_get::<_, i64>("issued_epoch")? != self.ledger.epoch
        {
            return Err(ChallengeRefusal::BindingMismatch.into());
        }
        if let Some(proof) = review.proof {
            self.final_review_time(locked, proof)?;
        } else {
            self.final_ceremony_time(locked)?;
        }
        let accepted = assertion.check(&challenge, &binding, key, locked.now)?;
        let actor = Actor {
            record: &actor.record,
            enrollment: Some(&actor.enrollment),
            assignments: std::slice::from_ref(&actor.assignment),
        };
        let (status, decision) = decide(
            request,
            request_status,
            &accepted,
            &actor,
            self.channel.channel(),
        )?;
        let grant = if status == ApprovalStatus::Approved {
            Some(
                NewGrant::for_decision(request, &decision, APPROVAL_GRANT_TTL_SECONDS)
                    .ok_or_else(integrity)?,
            )
        } else {
            None
        };
        let material = accepted
            .credential_update()
            .map(|u| u.public_material.as_slice());
        locked.one(
            "SELECT writ_ledger.m4_commit($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
            &[
                &challenge_id,
                &accepted.credential_id(),
                &locked.now.to_string(),
                &grant.as_ref().map(NewGrant::binding),
                &grant.as_ref().map(|g| g.expires_at().to_string()),
                &material,
            ],
        )?;
        let row = locked.one(
            "SELECT audit_seq FROM writ_ledger.m4_read_challenge($1,$2,$3,$4,$5,$6)",
            &[&challenge_id],
        )?;
        Ok(Finish::Commit(decision_outcome(
            grant.map(|g| g.label().clone()),
            row.try_get("audit_seq")?,
            false,
        )))
    }
}

fn decision_outcome(label: Option<GrantLabel>, ledger_seq: i64, replayed: bool) -> CeremonyOutcome {
    CeremonyOutcome {
        result: label.map_or(CeremonyResult::Denied, |grant| CeremonyResult::Approved {
            grant,
        }),
        ledger_seq,
        replayed,
    }
}
