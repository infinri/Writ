//! The M4 process pins the original envelope and a current service connection.
use super::super::delegation::{SessionPresenter, SessionSource};
use super::*;
use std::sync::Arc;
use writ_broker::{keys::KeySource, writ_kernel::json::Value};

/// Original versioned host envelope and its two independent signatures.
pub struct SessionSignatures {
    /// Canonical action inside the complete M5b envelope.
    pub envelope: Value,
    /// Host signature over the envelope.
    pub host_seal: Value,
    /// Independent issuer signature over the exact request and lineage.
    pub issuer_seal: Value,
}
/// The installation supplies the exact retained request and its current
/// authenticated connection independently of the approval page.
pub trait SessionReviewSource: SessionSource + Send + Sync {
    /// Original inputs corresponding to the stored, lineage-bound request ID.
    fn original(&self, id: &str) -> Result<SessionSignatures, StoreError>;
    /// Key source used by the trusted M4 process.
    fn keys(&self) -> &dyn KeySource;
}
#[derive(Clone, Copy, Default)]
pub(super) struct Review<'a> {
    pub(super) input: Option<&'a SessionSignatures>,
    pub(super) proof: Option<&'a SessionPresenter<'a>>,
}
impl<C: EffectiveClock> M4PostgresAuthority<C> {
    /// Configure the independently authenticated M5b service at startup.
    pub fn with_session_reviews(mut self, source: Arc<dyn SessionReviewSource>) -> Self {
        self.review_source = Some(source);
        self
    }
    pub(super) fn final_review_time(
        &self,
        locked: &mut Locked<'_, '_>,
        proof: &SessionPresenter<'_>,
    ) -> Checked<()> {
        let now = self
            .clock
            .read()
            .map_err(|_| Failure::Storage(unavailable(CATEGORY, "TIME_UNAVAILABLE")))?
            .effective;
        if now < locked.now {
            return Err(Failure::Storage(unavailable(CATEGORY, "TIME_UNAVAILABLE")));
        }
        proof
            .authenticate(&self.ledger, locked.tx, now)
            .map_err(Failure::Storage)?;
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
        Ok(())
    }
    pub(super) fn review<T>(
        &self,
        id: &str,
        operation: impl FnOnce(Review<'_>) -> Result<Result<T, ApprovalCode>, TxFailure>,
    ) -> Result<Result<T, ApprovalCode>, TxFailure> {
        let Some(source) = self
            .review_source
            .as_ref()
            .filter(|_| id.starts_with("delegated-"))
        else {
            return operation(Review::default());
        };
        let input = source
            .original(id)
            .map_err(|e| TxFailure::new(TxStage::Begin, e))?;
        let current = source.current(&input.envelope).ok();
        let proof = current.as_ref().map(|current| SessionPresenter {
            current: &**current,
            envelope: &input.envelope,
            host_seal: &input.host_seal,
            issuer_seal: &input.issuer_seal,
            keys: source.keys(),
            clock: &self.clock,
        });
        operation(Review {
            input: Some(&input),
            proof: proof.as_ref(),
        })
    }
}
