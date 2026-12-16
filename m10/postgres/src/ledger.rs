mod ceremony;
pub use ceremony::M4PostgresAuthority;
mod acceptance;
pub mod enterprise;
mod keys;
mod promotion;
mod reservation;
mod worker;
mod workflow;
pub use worker::{PostgresPromotionKeys, PostgresWorker};

use std::sync::Mutex;

use postgres::fallible_iterator::FallibleIterator;
use postgres::{Client, Config, Row};
use writ_broker::approval::{ApprovalRequest, ApprovalStatus};
use writ_broker::approval_store::RequestRecorded;
use writ_broker::clock::{timestamp_from_parts, ClockEvent};
use writ_broker::execute::{FailureRecord, Observation, PendingReceipt, Reconciled, Resolution};
use writ_broker::grants::ReceiptStatus;
use writ_broker::policy::ExclusiveHold;
use writ_broker::store::{LedgerStore, StoreError, Timestamp, TxFailure, TxStage};

use crate::{
    connect, driver_error, read_transaction, unavailable, write_transaction, Finish,
    MigrationBinding,
};

/// Durable execution status for an exact receipt identity under the current fence.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ExecutionReceipt {
    /// Current persisted receipt status.
    pub status: ReceiptStatus,
    /// Permit recorded at dispatch, if present. Historical receipts can lack one.
    pub permit_number: Option<u64>,
}

/// Scope-bound broker clock and audit ledger using an admitted PostgreSQL writer.
///
/// Migration and runtime roles are distinct. The database checks the runtime
/// login, exact verified migration identity and owner epoch on each operation.
pub struct PostgresLedger {
    client: Mutex<Client>,
    binding: MigrationBinding,
    epoch: i64,
}

impl PostgresLedger {
    /// Opens a TLS connection under the governed runtime login and verifies the
    /// supplied scope and ownership epoch. The caller must retain the epoch
    /// granted by the ownership operation.
    pub fn connect_tls(
        config: &Config,
        ca_pem: &[u8],
        binding: MigrationBinding,
        epoch: u64,
    ) -> Result<Self, StoreError> {
        let epoch = i64::try_from(epoch)
            .ok()
            .filter(|epoch| *epoch > 0)
            .ok_or_else(|| unavailable("open", "POSTGRES_FENCE_RANGE"))?;
        let ledger = Self {
            client: Mutex::new(connect(config, ca_pem)?),
            binding,
            epoch,
        };
        ledger.floor()?;
        Ok(ledger)
    }

    /// Discovers the status and original permit associated with an exact request.
    /// A missing match returns no receipt and never authorizes retrying an effect.
    pub fn discover_execution(
        &self,
        idempotency_key: &str,
        fingerprint: &str,
    ) -> Result<Option<ExecutionReceipt>, TxFailure> {
        const CATEGORY: &str = "transaction discover_execution";
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        read_transaction(&mut client, CATEGORY, |tx| {
            let row = tx.query_opt(
                "SELECT epoch, status, permit FROM writ_ledger.read_execution_receipt($1,$2,$3,$4,$5,$6,$7)",
                &[tenant, project, source, staged, epoch, &idempotency_key, &fingerprint],
            )
            .map_err(|error| driver_error(CATEGORY, &error))?
            .ok_or_else(|| unavailable("ownership", "POSTGRES_SCOPE_UNAVAILABLE"))?;
            let field_error = |error| driver_error(CATEGORY, &error);
            self.verify_epoch(row.try_get("epoch").map_err(field_error)?)?;
            let status: Option<&str> = row.try_get("status").map_err(field_error)?;
            let permit: Option<i64> = row.try_get("permit").map_err(field_error)?;
            match status {
                None if permit.is_none() => Ok(None),
                Some(status) => {
                    let status = ReceiptStatus::parse(status)
                        .ok_or_else(|| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
                    let permit_number = permit
                        .map(|permit| {
                            u64::try_from(permit)
                                .map_err(|_| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
                        })
                        .transpose()?;
                    Ok(Some(ExecutionReceipt {
                        status,
                        permit_number,
                    }))
                }
                None => Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
            }
        })
    }

    /// Stores a pending approval request and its creation audit together. An
    /// existing scoped request keeps its original context and terminal state.
    pub fn record_approval_request(
        &self,
        request: &ApprovalRequest,
    ) -> Result<RequestRecorded, TxFailure> {
        const CATEGORY: &str = "transaction approval_request";
        let fields = request.fields();
        if request.recovery_kernel_reference().is_some()
            || request.session_lineage().is_some()
            || fields.tenant_id != self.binding.tenant()
            || fields.project_id != self.binding.project()
        {
            return Err(TxFailure::new(
                TxStage::Body,
                unavailable(CATEGORY, StoreError::STATE_CONFLICT),
            ));
        }
        let context =
            writ_broker::writ_kernel::json::canonical(request.context()).map_err(|_| {
                TxFailure::new(TxStage::Body, unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
            })?;
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let row = tx.query_one(
                "SELECT * FROM writ_ledger.record_approval_request($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
                &[tenant, project, source, staged, epoch, &fields.request_id, &context, &request.fingerprint().as_str(),
                  &fields.created_at.to_string(), &fields.expires_at.to_string(), &fields.request_fingerprint,
                  &fields.policy_bundle_sha],
            ).map_err(|error| driver_error(CATEGORY, &error))?;
            let field_error = |error| driver_error(CATEGORY, &error);
            self.verify_epoch(row.try_get("epoch").map_err(field_error)?)?;
            let status: Option<&str> = row.try_get("status").map_err(field_error)?;
            let status = status.ok_or_else(|| unavailable(CATEGORY, StoreError::STATE_CONFLICT))?;
            let status = ApprovalStatus::parse(status)
                .ok_or_else(|| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
            if row.try_get::<_, bool>("created").map_err(field_error)? {
                Ok(Finish::Commit(RequestRecorded::Created))
            } else {
                Ok(Finish::Rollback(RequestRecorded::Exists(status)))
            }
        })
    }

    /// Expire due ordinary pending requests at this scope's persisted trusted-time floor.
    /// The return value counts only newly committed transitions. Exact terminal
    /// state can be recovered through the existing request entry after a lost reply.
    pub fn expire_pending_approvals(&self) -> Result<u64, TxFailure> {
        const CATEGORY: &str = "transaction approval_expiry";
        let observed = self
            .floor()
            .map_err(|e| TxFailure::new(TxStage::Begin, e))?
            .ok_or_else(|| {
                TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "TIME_UNAVAILABLE"))
            })?
            .to_string();
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let decode = |error| driver_error(CATEGORY, &error);
            let row = tx
                .query_one(
                    "SELECT * FROM writ_ledger.expire_pending_approvals($1,$2,$3,$4,$5,$6)",
                    &[tenant, project, source, staged, epoch, &observed],
                )
                .map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            let count = u64::try_from(row.try_get::<_, i64>("expired").map_err(decode)?)
                .map_err(|_| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
            Ok(if count == 0 {
                Finish::Rollback(0)
            } else {
                Finish::Commit(count)
            })
        })
    }

    /// Scans one admitted project's unresolved receipts and original permits
    /// for the broker while it holds its exclusive reconciliation gate.
    pub fn pending_receipts(
        &self,
        _gate: &ExclusiveHold<'_>,
    ) -> Result<Vec<PendingReceipt>, TxFailure> {
        const CATEGORY: &str = "transaction reconcile_scan";
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let params = self.binding.params(&epoch);
        read_transaction(&mut client, CATEGORY, |tx| {
            let mut rows = tx.query_raw(
                "SELECT * FROM writ_ledger.read_pending_execution($1,$2,$3,$4,$5) ORDER BY idempotency_key",
                params,
            ).map_err(|error| driver_error(CATEGORY, &error))?;
            let field_error = |error| driver_error(CATEGORY, &error);
            let mut pending = Vec::new();
            let mut authorized = false;
            while let Some(row) = rows.next().map_err(field_error)? {
                self.verify_epoch(row.try_get("epoch").map_err(field_error)?)?;
                authorized = true;
                if let Some(key) = row.try_get("idempotency_key").map_err(field_error)? {
                    let status = row.try_get::<_, &str>("status").map_err(field_error)?;
                    let status = ReceiptStatus::parse(status)
                        .filter(|status| {
                            matches!(
                                status,
                                ReceiptStatus::Dispatched | ReceiptStatus::UnknownReconcile
                            )
                        })
                        .ok_or_else(|| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
                    let permit_number = row
                        .try_get::<_, Option<i64>>("permit")
                        .map_err(field_error)?
                        .map(u64::try_from)
                        .transpose()
                        .map_err(|_| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
                    pending.push(PendingReceipt {
                        tenant_id: self.binding.tenant().into(),
                        idempotency_key: key,
                        fingerprint: row.try_get("fingerprint").map_err(field_error)?,
                        status,
                        permit_number,
                    });
                }
            }
            if !authorized {
                return Err(unavailable("ownership", "POSTGRES_SCOPE_UNAVAILABLE"));
            }
            Ok(pending)
        })
    }

    /// Commits the exclusive broker reconciliation batch. Only the broker can
    /// construct the resolutions from its evidence. An unresolved effect remains charged.
    pub fn reconcile(
        &self,
        _gate: &ExclusiveHold<'_>,
        resolutions: &[Resolution],
    ) -> Result<Reconciled, TxFailure> {
        const CATEGORY: &str = "transaction reconcile";
        let conflict = || unavailable(CATEGORY, StoreError::STATE_CONFLICT);
        let mut keys = Vec::new();
        let mut fingerprints = Vec::new();
        let mut permits = Vec::new();
        let mut outcomes = vec![String::from("writ-reconciliation/2")];
        for resolution in resolutions {
            let receipt = resolution.receipt();
            if receipt.tenant_id != self.binding.tenant() {
                return Err(TxFailure::new(TxStage::Body, conflict()));
            }
            let permit = receipt
                .permit_number
                .map(i64::try_from)
                .transpose()
                .map_err(|_| TxFailure::new(TxStage::Body, conflict()))?;
            let observed = resolution.observed();
            if permit == Some(0) || (observed.is_some() && permit.is_none()) {
                return Err(TxFailure::new(TxStage::Body, conflict()));
            }
            keys.push(receipt.idempotency_key.as_str());
            fingerprints.push(receipt.fingerprint.as_str());
            permits.push(permit);
            let outcome = observed.unwrap_or(ReceiptStatus::UnknownReconcile);
            outcomes.push(format!("{}/{}", receipt.status.as_str(), outcome.as_str()));
        }
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let result = tx
                .query_one(
                    "SELECT * FROM writ_ledger.reconcile_execution($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                    &[
                        tenant,
                        project,
                        source,
                        staged,
                        epoch,
                        &keys,
                        &fingerprints,
                        &permits,
                        &outcomes,
                    ],
                )
                .map_err(|error| {
                    if error.code().is_some_and(|code| code.code() == "W0001") {
                        conflict()
                    } else {
                        driver_error(CATEGORY, &error)
                    }
                })?;
            let field_error = |error| driver_error(CATEGORY, &error);
            self.verify_epoch(result.try_get("epoch").map_err(field_error)?)?;
            let count = |field: &str| {
                let value = result.try_get::<_, i64>(field).map_err(field_error)?;
                u64::try_from(value).map_err(|_| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
            };
            Ok(Finish::Commit(Reconciled {
                observed_success: count("successes")?,
                observed_failure: count("failures")?,
                unknown: count("unknowns")?,
                ..Reconciled::default()
            }))
        })
    }

    /// Records a broker-issued effect observation, its original permit and the quota
    /// release in one fenced transaction. A repeat or a different request conflicts.
    pub fn observe_effect(&self, observation: &Observation<'_>) -> Result<(), TxFailure> {
        const CATEGORY: &str = "transaction observe";
        let receipt = observation.receipt();
        if receipt.tenant_id() != self.binding.tenant() {
            return Err(TxFailure::new(
                TxStage::Body,
                unavailable(CATEGORY, StoreError::STATE_CONFLICT),
            ));
        }
        let permit = i64::try_from(observation.permit_number())
            .ok()
            .filter(|n| *n > 0)
            .ok_or_else(|| {
                TxFailure::new(
                    TxStage::Body,
                    unavailable(CATEGORY, StoreError::STATE_CONFLICT),
                )
            })?;
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let row = tx.query_one(
                "SELECT epoch, observed FROM writ_ledger.observe_execution($1,$2,$3,$4,$5,$6,$7,
                    'writ-observation/1/' || $9::text || '/' || $8::bigint::text)",
                &[tenant, project, source, staged, epoch, &receipt.idempotency_key(),
                  &receipt.fingerprint(), &permit, &observation.status().as_str()],
            ).map_err(|error| driver_error(CATEGORY, &error))?;
            let field_error = |error| driver_error(CATEGORY, &error);
            self.verify_epoch(row.try_get("epoch").map_err(field_error)?)?;
            if !row.try_get::<_, bool>("observed").map_err(field_error)? {
                return Err(unavailable(CATEGORY, StoreError::STATE_CONFLICT));
            }
            Ok(Finish::Commit(()))
        })
    }

    fn verify_epoch(&self, stored: Option<i64>) -> Result<(), StoreError> {
        let stored = stored
            .and_then(|value| u64::try_from(value).ok())
            .filter(|value| *value > 0)
            .ok_or_else(|| unavailable("ownership", "POSTGRES_SCOPE_UNAVAILABLE"))?;
        if stored != self.epoch as u64 {
            return Err(StoreError::Fenced {
                mine: self.epoch as u64,
                stored,
            });
        }
        Ok(())
    }

    fn read_floor_row(
        &self,
        category: &str,
        row: Option<Row>,
    ) -> Result<Option<Timestamp>, StoreError> {
        let row = row.ok_or_else(|| unavailable("ownership", "POSTGRES_SCOPE_UNAVAILABLE"))?;
        let field_error = |error| driver_error(category, &error);
        self.verify_epoch(row.try_get("epoch").map_err(field_error)?)?;
        let seconds: Option<i64> = row.try_get("floor_s").map_err(field_error)?;
        let nanos: Option<i32> = row.try_get("floor_ns").map_err(field_error)?;
        match (seconds, nanos) {
            (None, None) => Ok(None),
            (Some(seconds), Some(nanos)) => u32::try_from(nanos)
                .ok()
                .and_then(|nanos| timestamp_from_parts(seconds, nanos))
                .map(Some)
                .ok_or_else(|| unavailable(category, "POSTGRES_INTEGRITY")),
            _ => Err(unavailable(category, "POSTGRES_INTEGRITY")),
        }
    }

    fn floor(&self) -> Result<Option<Timestamp>, StoreError> {
        const CATEGORY: &str = "read time_floor";
        let mut client = self
            .client
            .lock()
            .map_err(|_| unavailable(CATEGORY, "POSTGRES_LOCK"))?;
        let epoch = Some(self.epoch);
        read_transaction(&mut client, CATEGORY, |tx| {
            let row = tx
                .query_opt(
                    "SELECT epoch, floor_s, floor_ns FROM writ_ledger.read_floor($1,$2,$3,$4,$5)",
                    &self.binding.params(&epoch),
                )
                .map_err(|error| driver_error(CATEGORY, &error))?;
            self.read_floor_row(CATEGORY, row)
        })
        .map_err(StoreError::from)
    }

    fn raise_floor(&self, at: Timestamp) -> Result<Timestamp, StoreError> {
        const CATEGORY: &str = "transaction time_floor";
        let seconds = at.unix_seconds();
        let nanos = at.subsec_nanos();
        if timestamp_from_parts(seconds, nanos).is_none() {
            return Err(unavailable(CATEGORY, "POSTGRES_TIME_RANGE"));
        }
        let nanos = nanos as i32;
        let mut client = self
            .client
            .lock()
            .map_err(|_| unavailable(CATEGORY, "POSTGRES_LOCK"))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let row = tx
                .query_opt(
                    "SELECT epoch, floor_s, floor_ns FROM writ_ledger.raise_floor($1,$2,$3,$4,$5,$6,$7)",
                    &[tenant, project, source, staged, epoch, &seconds, &nanos],
                )
                .map_err(|error| driver_error(CATEGORY, &error))?;
            self.read_floor_row(CATEGORY, row)?
                .map(Finish::Commit)
                .ok_or_else(|| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
        })
        .map_err(StoreError::from)
    }

    /// Commits a lifecycle failure and its refusal audit together under the
    /// current fence, including the furthest possibly durable effect progress.
    pub fn record_failure(&self, code: &str, record: &FailureRecord) -> Result<(), StoreError> {
        const CATEGORY: &str = "transaction audit";
        let mut client = self
            .client
            .lock()
            .map_err(|_| unavailable(CATEGORY, "POSTGRES_LOCK"))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let stored = tx
                .query_one(
                    "SELECT writ_ledger.record_failure($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
                    &[
                        tenant,
                        project,
                        source,
                        staged,
                        epoch,
                        &code,
                        &record.transaction(),
                        &record.stage(),
                        &record.category(),
                        &record.code(),
                        &record.progress(),
                        &record.possible_progress(),
                        &record.outcome_unknown(),
                    ],
                )
                .and_then(|row| row.try_get(0))
                .map_err(|error| driver_error(CATEGORY, &error))?;
            self.verify_epoch(stored).map(Finish::Commit)
        })
        .map_err(StoreError::from)
    }

    fn audit(&self, code: &str, event: Option<&ClockEvent>) -> Result<(), StoreError> {
        const CATEGORY: &str = "transaction audit";
        let effective = event
            .and_then(|event| event.effective)
            .map(|at| at.to_string());
        let wall = event.and_then(|event| event.wall).map(|at| at.to_string());
        let floor = event.and_then(|event| event.floor).map(|at| at.to_string());
        let operator = event.and_then(|event| event.operator.as_deref());
        let class = if event.is_some() { "clock" } else { "refusal" };
        let mut client = self
            .client
            .lock()
            .map_err(|_| unavailable(CATEGORY, "POSTGRES_LOCK"))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let stored = tx
                .query_one(
                    "SELECT writ_ledger.append_audit($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
                    &[
                        tenant, project, source, staged, epoch, &class, &code, &effective, &wall,
                        &floor, &operator,
                    ],
                )
                .and_then(|row| row.try_get(0))
                .map_err(|error| driver_error(CATEGORY, &error))?;
            self.verify_epoch(stored).map(Finish::Commit)
        })
        .map_err(StoreError::from)
    }
}

impl LedgerStore for PostgresLedger {
    fn owner_epoch(&self) -> u64 {
        self.epoch as u64
    }

    fn record_refusal(&mut self, code: &str) -> Result<(), StoreError> {
        self.audit(code, None)
    }

    fn time_floor(&self) -> Result<Option<Timestamp>, StoreError> {
        self.floor()
    }

    fn raise_time_floor(&mut self, at: Timestamp) -> Result<Timestamp, StoreError> {
        self.raise_floor(at)
    }

    fn record_clock_event(&mut self, event: &ClockEvent) -> Result<(), StoreError> {
        self.audit(event.kind.as_str(), Some(event))
    }
}

impl LedgerStore for &PostgresLedger {
    fn owner_epoch(&self) -> u64 {
        self.epoch as u64
    }

    fn record_refusal(&mut self, code: &str) -> Result<(), StoreError> {
        self.audit(code, None)
    }

    fn time_floor(&self) -> Result<Option<Timestamp>, StoreError> {
        self.floor()
    }

    fn raise_time_floor(&mut self, at: Timestamp) -> Result<Timestamp, StoreError> {
        self.raise_floor(at)
    }

    fn record_clock_event(&mut self, event: &ClockEvent) -> Result<(), StoreError> {
        self.audit(event.kind.as_str(), Some(event))
    }
}
