//! Provider-neutral enterprise preparation. None of these types is an M4 decision or grant.
use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};
use postgres::{types::ToSql, Transaction};
use writ_broker::approval::ApprovalRequest;
use writ_broker::grants::Verdict;
use writ_broker::human::SubjectId;
use writ_broker::store::{StoreError, TxFailure, TxStage};
use writ_broker::writ_kernel::json::{self, Digest, Value};

const CATEGORY: &str = "transaction enterprise_identity";

/// The result supplied by the deployment's independently configured, authenticated verifier.
/// It is corroborated against the current issuer, audience, enrollment, nonce and MFA profile in PostgreSQL.
pub struct EnterpriseMfa {
    /// Stable human subject under the validated issuer.
    pub subject: SubjectId,
    /// The validated audience (and authorized party where applicable).
    pub audience: String,
    /// The provider-verified credential identity.
    pub credential: String,
    /// The signed token's nonce.
    pub nonce: String,
    /// Authenticated assurance class.
    pub acr: String,
    /// Authenticated methods.
    pub amr: Vec<String>,
    /// Signed authentication time in Unix seconds.
    pub authenticated: i64,
    /// Signed expiry in Unix seconds.
    pub expires: i64,
    /// SHA-256 of the original validated signed assertion.
    pub token_digest: Digest,
}

/// Implement only in a separately configured provider adapter. It owns code/PKCE exchange,
/// TLS, issuer-key verification, MFA policy, one-use callback state and browser-session binding.
pub trait EnterpriseVerifier {
    /// Private, server-held ceremony state.
    type Pending;
    /// The presentation that the authenticated browser may receive.
    type Presentation;
    /// Provider-specific unavailability or refusal.
    type Error;
    /// Bind a new login to the server-issued nonce and its authenticated browser session.
    fn begin(
        &self,
        nonce: &str,
        session: &[u8],
    ) -> Result<(Self::Pending, Self::Presentation), Self::Error>;
    /// Verify the fresh callback, including the original browser session and nonce.
    fn finish(
        &self,
        pending: &Self::Pending,
        session: &[u8],
        callback: &[u8],
    ) -> Result<EnterpriseMfa, Self::Error>;
}

/// Server-held binding to one installed ledger and one installed verifier, fixed for both calls.
pub struct EnterpriseChannel<'a, V> {
    ledger: &'a PostgresLedger,
    verifier: &'a V,
}

/// Distinguishes storage failure, a bound authority refusal and provider verification failure.
#[derive(Debug)]
pub enum EnterpriseError<E> {
    /// The enterprise challenge was not eligible.
    Refused,
    /// The separately configured provider refused or was unavailable.
    Provider(E),
    /// PostgreSQL failed, including a potentially unknown commit.
    Storage(TxFailure),
}

/// Immutable state of the original enterprise review. It cannot be constructed from callback fields.
pub struct PendingReview<'a, V: EnterpriseVerifier> {
    channel: &'a EnterpriseChannel<'a, V>,
    operation: String,
    nonce: String,
    pending: V::Pending,
    session_digest: Digest,
}

/// Authenticated callback for this exact pending review. Recording can be retried after transaction uncertainty.
pub struct VerifiedReview<'a, V: EnterpriseVerifier> {
    review: &'a PendingReview<'a, V>,
    claims: EnterpriseMfa,
}

impl PostgresLedger {
    fn identity_transaction<T>(
        &self,
        body: impl FnOnce(
            &mut Transaction<'_>,
            &[&(dyn ToSql + Sync); 5],
        ) -> Result<Finish<T>, StoreError>,
    ) -> Result<T, TxFailure> {
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let e = Some(self.epoch);
        let scope = self.binding.params(&e);
        write_transaction(&mut client, CATEGORY, |tx| body(tx, &scope))
    }

    /// Enroll this human and the registrar's complete reviewed alias set in one scoped transaction.
    pub fn enroll_enterprise_approver(
        &self,
        id: &str,
        human: &SubjectId,
        credential: &str,
        links: &[SubjectId],
    ) -> Result<bool, TxFailure> {
        let linked = Value::Arr(
            links
                .iter()
                .map(|subject| {
                    json::obj([
                        ("issuer", json::s(&subject.issuer)),
                        ("subject", json::s(&subject.subject)),
                    ])
                })
                .collect(),
        )
        .to_json_text();
        self.identity_transaction(|tx, [t, p, s, g, e]| {
            let enroll = "SELECT writ_ledger.enterprise_enroll($1,$2,$3,$4,$5,$6::text::uuid,$7,$8,$9,false)";
            let params: &[&(dyn ToSql + Sync)] = &[*t, *p, *s, *g, *e, &id, &human.issuer, &human.subject, &credential];
            if !call_bool(tx, enroll, params)? {
                return Ok(Finish::Rollback(false));
            }
            let bound = call_bool(tx,
                "SELECT writ_ledger.enterprise_link_enrollment($1,$2,$3,$4,$5,$6::text::uuid,$7::text::jsonb)",
                &[*t, *p, *s, *g, *e, &id, &linked],
            )?;
            Ok(finish_bool(bound))
        })
    }

    /// Permanently withdraw one scoped enrollment; matching retries preserve the original revocation.
    pub fn revoke_enterprise_approver(
        &self,
        id: &str,
        human: &SubjectId,
        credential: &str,
    ) -> Result<bool, TxFailure> {
        self.identity_transaction(|tx, [t, p, s, g, e]| {
            let ok = call_bool(
                tx,
                "SELECT writ_ledger.enterprise_enroll($1,$2,$3,$4,$5,$6::text::uuid,$7,$8,$9,true)",
                &[
                    *t,
                    *p,
                    *s,
                    *g,
                    *e,
                    &id,
                    &human.issuer,
                    &human.subject,
                    &credential,
                ],
            )?;
            Ok(finish_bool(ok))
        })
    }
}

/// A server-held pending review and the provider's browser presentation.
pub type ReviewStart<'a, V> = Result<
    (
        PendingReview<'a, V>,
        <V as EnterpriseVerifier>::Presentation,
    ),
    EnterpriseError<<V as EnterpriseVerifier>::Error>,
>;

impl<'a, V: EnterpriseVerifier> EnterpriseChannel<'a, V> {
    /// Fix the separately provisioned verifier and its scoped TLS database connection.
    pub fn new(ledger: &'a PostgresLedger, verifier: &'a V) -> Self {
        Self { ledger, verifier }
    }

    /// Bind an exact displayed ordinary request, immutable human intent and enrolled approver to its nonce.
    pub fn begin(
        &'a self,
        request: &ApprovalRequest,
        operation: &str,
        enrollment: &str,
        intent: Verdict,
        session: &[u8],
    ) -> ReviewStart<'a, V> {
        if session.is_empty()
            || request.fields().tenant_id != self.ledger.binding.tenant()
            || request.fields().project_id != self.ledger.binding.project()
            || request.session_lineage().is_some()
            || request.recovery_kernel_reference().is_some()
        {
            return Err(EnterpriseError::Refused);
        }
        let result = self.ledger.identity_transaction(|tx, [t, p, s, g, e]| {
            let sql = "SELECT writ_ledger.begin_enterprise_review($1,$2,$3,$4,$5,$6::text::uuid,$7::text::uuid,$8,$9,$10)::text";
            let params: &[&(dyn ToSql + Sync)] = &[*t, *p, *s, *g, *e, &operation, &enrollment,
                &request.request_id(), &request.fingerprint().as_str(), &intent.as_str()];
            let nonce = tx.query_one(sql, params)
                .and_then(|row| row.try_get::<_, Option<String>>(0))
                .map_err(|error| driver_error(CATEGORY, &error))?;
            Ok(Finish::commit_if_present(nonce))
        }).map_err(EnterpriseError::Storage)?;
        let nonce = result.ok_or(EnterpriseError::Refused)?;
        let (pending, presentation) = self
            .verifier
            .begin(&nonce, session)
            .map_err(EnterpriseError::Provider)?;
        Ok((
            PendingReview {
                channel: self,
                operation: operation.into(),
                nonce,
                pending,
                session_digest: Digest::of_bytes(session),
            },
            presentation,
        ))
    }
}

impl<'a, V: EnterpriseVerifier> PendingReview<'a, V> {
    /// Authenticate this callback using the same fixed provider. No claim is accepted from the application.
    pub fn verify(
        &'a self,
        session: &[u8],
        callback: &[u8],
    ) -> Result<VerifiedReview<'a, V>, EnterpriseError<V::Error>> {
        if session.is_empty() || self.session_digest != Digest::of_bytes(session) {
            return Err(EnterpriseError::Refused);
        }
        let claims = self
            .channel
            .verifier
            .finish(&self.pending, session, callback)
            .map_err(EnterpriseError::Provider)?;
        if claims.nonce != self.nonce {
            return Err(EnterpriseError::Refused);
        }
        Ok(VerifiedReview {
            review: self,
            claims,
        })
    }
}

impl<V: EnterpriseVerifier> VerifiedReview<'_, V> {
    /// Atomically corroborate and record the fresh MFA evidence, then recheck its human intent, permissions and separation.
    /// This receipt never mints an M4 grant. A commit with uncertain delivery may be retried with this same value.
    pub fn record(&self) -> Result<bool, TxFailure> {
        let c = &self.claims;
        self.review.channel.ledger.identity_transaction(|tx, [t, p, s, g, e]| {
            let verify = "SELECT writ_ledger.verify_enterprise_challenge($1,$2,$3,$4,$5,$6::text::uuid,$7::text::uuid,$8,$9,$10,$11,$12,$13,$14,$15,$16)";
            let params: &[&(dyn ToSql + Sync)] = &[*t, *p, *s, *g, *e, &self.review.operation,
                &self.review.nonce, &c.subject.issuer, &c.audience, &c.subject.subject, &c.credential,
                &c.acr, &c.amr, &c.authenticated, &c.expires, &c.token_digest.as_str()];
            if !call_bool(tx, verify, params)? {
                return Ok(Finish::Rollback(false));
            }
            let sql = "SELECT nonce::text FROM writ_ledger.read_enterprise_review($1,$2,$3,$4,$5,$6::text::uuid,$7)";
            let params: &[&(dyn ToSql + Sync)] = &[*t, *p, *s, *g, *e, &self.review.operation, &c.token_digest.as_str()];
            let nonce = tx.query_opt(sql, params)
                .and_then(|row| row.map(|value| value.try_get::<_, String>(0)).transpose())
                .map_err(|error| driver_error(CATEGORY, &error))?;
            Ok(finish_bool(nonce.as_deref() == Some(self.review.nonce.as_str())))
        })
    }
}

fn call_bool(
    tx: &mut Transaction<'_>,
    sql: &str,
    params: &[&(dyn ToSql + Sync)],
) -> Result<bool, StoreError> {
    tx.query_one(sql, params)
        .and_then(|row| row.try_get(0))
        .map_err(|error| driver_error(CATEGORY, &error))
}

fn finish_bool(accepted: bool) -> Finish<bool> {
    if accepted {
        Finish::Commit(true)
    } else {
        Finish::Rollback(false)
    }
}
