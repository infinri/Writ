//! Request-side accounting for an installation-owned meter namespace.

use std::io;

use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use writ_managed_model::{
    meter::{final_charge, read_charge},
    stream::{ReservationJournal, TokenBudget, TransportAttempt, Usage},
};

use crate::meter_store::{sequence, StoreError};

pub struct ReservationStore {
    connection: Connection,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Reservation {
    pub provider_id: String,
    pub sequence: u64,
    pub limit: Usage,
    pub measured: Option<Usage>,
}

impl ReservationStore {
    pub fn attach(connection: Connection) -> Result<Self, StoreError> {
        crate::meter_store::require_durability(&connection)?;
        connection.pragma_update(None, "foreign_keys", true)?;
        connection.execute_batch(
            "CREATE TABLE IF NOT EXISTS writ_request_budget_v1 (
                request_id TEXT PRIMARY KEY,
                allowance TEXT NOT NULL
             ) STRICT, WITHOUT ROWID;
             CREATE TABLE IF NOT EXISTS writ_request_reservation_v1 (
                request_id TEXT NOT NULL REFERENCES writ_request_budget_v1,
                attempt INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND 9007199254740991),
                provider_id TEXT NOT NULL,
                reservation TEXT NOT NULL,
                charge TEXT,
                PRIMARY KEY (request_id, attempt)
             ) STRICT, WITHOUT ROWID;",
        )?;
        Ok(Self { connection })
    }

    /// Claim a fresh request ID before creating a budget. A request ID already
    /// present after a restart is for charge reconciliation only.
    pub fn begin<'a>(
        &'a mut self,
        request_id: &'a str,
        allowance: Usage,
    ) -> Result<TokenBudget<'a>, StoreError> {
        let identity = TransportAttempt {
            request_id,
            provider_id: "budget",
            sequence: 1,
        };
        let encoded = final_charge(identity, allowance)?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let written = transaction.execute(
            "INSERT INTO writ_request_budget_v1 (request_id, allowance)
             VALUES (?1, ?2) ON CONFLICT (request_id) DO NOTHING",
            params![request_id, encoded],
        )?;
        if written != 1 {
            return Err(StoreError::Conflict);
        }
        let retained: Option<String> = transaction
            .query_row(
                "SELECT allowance FROM writ_request_budget_v1 WHERE request_id = ?1",
                [request_id],
                |row| row.get(0),
            )
            .optional()?;
        if retained.as_deref() != Some(encoded.as_str()) {
            return Err(StoreError::WriteNotRetained);
        }
        transaction.commit()?;
        Ok(TokenBudget::with_journal(
            request_id,
            allowance,
            ClaimedRequest { store: self },
        ))
    }

    /// Enumerate exact reservations in dispatch order for caller-led recovery.
    pub fn reservations(&self, request_id: &str) -> Result<Vec<Reservation>, StoreError> {
        let mut query = self.connection.prepare(
            "SELECT provider_id, attempt, reservation, charge
             FROM writ_request_reservation_v1 WHERE request_id = ?1 ORDER BY attempt",
        )?;
        let mut rows = query.query([request_id])?;
        let mut result = Vec::new();
        while let Some(row) = rows.next()? {
            let provider_id: String = row.get(0)?;
            let sequence =
                u64::try_from(row.get::<_, i64>(1)?).map_err(|_| StoreError::Conflict)?;
            let attempt = TransportAttempt {
                request_id,
                provider_id: &provider_id,
                sequence,
            };
            let limit: String = row.get(2)?;
            let charge: Option<String> = row.get(3)?;
            let reservation = Reservation {
                provider_id: provider_id.clone(),
                sequence,
                limit: read_charge(limit.as_bytes(), attempt)?,
                measured: charge
                    .map(|value| read_charge(value.as_bytes(), attempt))
                    .transpose()?,
            };
            result.push(reservation);
        }
        Ok(result)
    }

    /// Bind a final reading to an existing exact attempt. Conflicting readings
    /// never replace the first one. Use the independent meter for recovery.
    pub fn reconcile(
        &mut self,
        attempt: TransportAttempt<'_>,
        measured: Usage,
    ) -> Result<(), StoreError> {
        let charge = final_charge(attempt, measured)?;
        let sequence = sequence(attempt)?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let retained = find_charge(&transaction, attempt, sequence)?;
        match retained {
            Some(Some(previous)) if previous == charge => {}
            Some(None) => {
                let written = transaction.execute(
                    "UPDATE writ_request_reservation_v1 SET charge = ?4
                     WHERE request_id = ?1 AND attempt = ?2 AND provider_id = ?3",
                    params![attempt.request_id, sequence, attempt.provider_id, charge],
                )?;
                if written != 1
                    || find_charge(&transaction, attempt, sequence)? != Some(Some(charge))
                {
                    return Err(StoreError::WriteNotRetained);
                }
            }
            _ => return Err(StoreError::Conflict),
        }
        transaction.commit()?;
        Ok(())
    }

    fn insert_reservation(
        &mut self,
        attempt: TransportAttempt<'_>,
        limit: Usage,
    ) -> Result<(), StoreError> {
        let encoded = final_charge(attempt, limit)?;
        let sequence = sequence(attempt)?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let written = transaction.execute(
            "INSERT INTO writ_request_reservation_v1
             (request_id, attempt, provider_id, reservation) VALUES (?1, ?2, ?3, ?4)
             ON CONFLICT (request_id, attempt) DO NOTHING",
            params![attempt.request_id, sequence, attempt.provider_id, encoded],
        )?;
        if written != 1 {
            return Err(StoreError::Conflict);
        }
        let retained: Option<String> = transaction
            .query_row(
                "SELECT reservation FROM writ_request_reservation_v1
                 WHERE request_id = ?1 AND attempt = ?2 AND provider_id = ?3 AND charge IS NULL",
                params![attempt.request_id, sequence, attempt.provider_id],
                |row| row.get(0),
            )
            .optional()?;
        if retained.as_deref() != Some(encoded.as_str()) {
            return Err(StoreError::WriteNotRetained);
        }
        transaction.commit()?;
        Ok(())
    }
}

struct ClaimedRequest<'a> {
    store: &'a mut ReservationStore,
}

impl ReservationJournal for ClaimedRequest<'_> {
    fn reserve(&mut self, attempt: TransportAttempt<'_>, limit: Usage) -> io::Result<()> {
        self.store
            .insert_reservation(attempt, limit)
            .map_err(journal_error)
    }

    fn record_final(&mut self, attempt: TransportAttempt<'_>, measured: Usage) -> io::Result<()> {
        self.store
            .reconcile(attempt, measured)
            .map_err(journal_error)
    }
}

fn find_charge(
    connection: &Connection,
    attempt: TransportAttempt<'_>,
    sequence: i64,
) -> Result<Option<Option<String>>, rusqlite::Error> {
    connection
        .query_row(
            "SELECT charge FROM writ_request_reservation_v1
             WHERE request_id = ?1 AND attempt = ?2 AND provider_id = ?3",
            params![attempt.request_id, sequence, attempt.provider_id],
            |row| row.get(0),
        )
        .optional()
}

fn journal_error(error: StoreError) -> io::Error {
    io::Error::other(format!("reservation store: {error:?}"))
}
