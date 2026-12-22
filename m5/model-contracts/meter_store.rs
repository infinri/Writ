//! Durable final charges for a single independent meter namespace.
//!
//! The installation owns the database path and supplies final counts from its
//! independently measured source. This store has no provider-body input.

use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use writ_managed_model::{
    meter::{final_charge, read_charge, Lookup, ProtocolError},
    stream::{TransportAttempt, Usage},
};

const MAX_FINAL_CHARGE_BATCH: usize = 128;

const SCHEMA: &str = "
    CREATE TABLE IF NOT EXISTS writ_meter_namespace_v1 (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        namespace TEXT
    ) STRICT, WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS writ_meter_final_v1 (
        request_id TEXT NOT NULL,
        provider_id TEXT NOT NULL,
        attempt INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND 9007199254740991),
        reply TEXT NOT NULL CHECK (length(CAST(reply AS BLOB)) BETWEEN 1 AND 4096),
        PRIMARY KEY (request_id, provider_id, attempt)
    ) STRICT, WITHOUT ROWID;
";

#[derive(Debug)]
pub enum StoreError {
    Durability,
    Protocol(ProtocolError),
    Sql(rusqlite::Error),
    Conflict,
    WriteNotRetained,
    BatchTooLarge,
    InvalidRecoveryLimit,
    MeterBinding,
}

impl From<ProtocolError> for StoreError {
    fn from(error: ProtocolError) -> Self {
        Self::Protocol(error)
    }
}

impl From<rusqlite::Error> for StoreError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Sql(error)
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Recorded {
    Committed,
    AlreadyRecorded,
}

pub struct Store {
    connection: Connection,
    namespace: Option<String>,
}

impl Store {
    /// Use an installation-owned, dedicated on-disk database for this meter.
    pub fn attach(connection: Connection) -> Result<Self, StoreError> {
        Self::attach_meter(connection, None)
    }

    /// Set the independent namespace on an empty ledger, or reopen it under
    /// the original identity. Existing unbound charges remain legacy data.
    pub fn attach_for_namespace(
        connection: Connection,
        namespace: &str,
    ) -> Result<Self, StoreError> {
        if !(1..=128).contains(&namespace.len())
            || !namespace
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b"_-.:".contains(&byte))
        {
            return Err(StoreError::MeterBinding);
        }
        Self::attach_meter(connection, Some(namespace))
    }

    fn attach_meter(
        mut connection: Connection,
        expected: Option<&str>,
    ) -> Result<Self, StoreError> {
        require_durability(&connection)?;
        let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        transaction.execute_batch(SCHEMA)?;
        let namespace: Option<Option<String>> = transaction
            .query_row(
                "SELECT namespace FROM writ_meter_namespace_v1 WHERE singleton = 1",
                [],
                |row| row.get(0),
            )
            .optional()?;
        if let Some(namespace) = namespace {
            if namespace.as_deref() != expected {
                return Err(StoreError::MeterBinding);
            }
        } else {
            let written = transaction.execute(
                "INSERT INTO writ_meter_namespace_v1 (singleton, namespace)
                 SELECT 1, ?1 WHERE ?1 IS NULL OR NOT EXISTS (SELECT 1 FROM writ_meter_final_v1)",
                [expected],
            )?;
            if written != 1 {
                return Err(StoreError::MeterBinding);
            }
            let retained: Option<String> = transaction.query_row(
                "SELECT namespace FROM writ_meter_namespace_v1 WHERE singleton = 1",
                [],
                |row| row.get(0),
            )?;
            if retained.as_deref() != expected {
                return Err(StoreError::WriteNotRetained);
            }
        }
        transaction.commit()?;
        Ok(Self {
            connection,
            namespace: expected.map(str::to_owned),
        })
    }

    /// Persist an independently measured final count once. On an uncertain
    /// commit, retry the exact original identity and counts.
    pub fn record_final(
        &mut self,
        attempt: TransportAttempt<'_>,
        usage: Usage,
    ) -> Result<Recorded, StoreError> {
        let mut recorded = self.record_final_batch(&[(attempt, usage)])?;
        Ok(recorded.remove(0))
    }

    /// Persist up to 128 final measurements from the independently verified
    /// source in input order. One malformed or conflicting reading rejects
    /// the entire batch. On an uncertain commit, retry the original batch.
    pub fn record_final_batch(
        &mut self,
        charges: &[(TransportAttempt<'_>, Usage)],
    ) -> Result<Vec<Recorded>, StoreError> {
        if charges.len() > MAX_FINAL_CHARGE_BATCH {
            return Err(StoreError::BatchTooLarge);
        }
        if charges.is_empty() {
            return Ok(Vec::new());
        }
        let rows = charges
            .iter()
            .map(|&(attempt, usage)| {
                Ok((attempt, sequence(attempt)?, final_charge(attempt, usage)?))
            })
            .collect::<Result<Vec<_>, ProtocolError>>()?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut writes = Vec::with_capacity(rows.len());
        {
            let mut insert = transaction.prepare(
                "INSERT INTO writ_meter_final_v1 (request_id, provider_id, attempt, reply)
                 VALUES (?1, ?2, ?3, ?4)
                 ON CONFLICT (request_id, provider_id, attempt) DO NOTHING",
            )?;
            for (attempt, sequence, reply) in &rows {
                writes.push(insert.execute(params![
                    attempt.request_id,
                    attempt.provider_id,
                    sequence,
                    reply
                ])?);
            }
        }
        let mut results = Vec::with_capacity(rows.len());
        for ((attempt, sequence, reply), wrote) in rows.into_iter().zip(writes) {
            let retained = lookup(&transaction, attempt, sequence)?;
            let exact = retained.as_deref() == Some(reply.as_str());
            results.push(match (wrote, exact) {
                (1, true) => Recorded::Committed,
                (0, true) => Recorded::AlreadyRecorded,
                (0, false) if retained.is_some() => return Err(StoreError::Conflict),
                _ => return Err(StoreError::WriteNotRetained),
            });
        }
        transaction.commit()?;
        Ok(results)
    }

    /// Serve one accepted reader connection using the installation's allowed
    /// client UID. This accepts queries only, with writes supplied separately
    /// via the reviewed independent measurement producer.
    #[cfg(target_os = "linux")]
    pub fn serve(
        &self,
        peer: std::os::unix::net::UnixStream,
        client_uid: u32,
        timeout: std::time::Duration,
    ) -> std::io::Result<()> {
        let reply = |lookup: &Lookup| {
            self.reply_lookup(lookup)
                .map_err(|_| std::io::ErrorKind::InvalidData.into())
        };
        match self.namespace.as_deref() {
            Some(namespace) => writ_managed_model::meter::serve_bound_meter_lookup(
                peer, client_uid, timeout, namespace, reply,
            ),
            None => writ_managed_model::meter::serve_meter_lookup(peer, client_uid, timeout, reply),
        }
    }

    /// Accept one charge on the separately provisioned producer socket.
    /// Acknowledgment is emitted only after the charge is durably recorded.
    #[cfg(target_os = "linux")]
    pub fn serve_ingest(
        &mut self,
        peer: std::os::unix::net::UnixStream,
        producer_uid: u32,
        timeout: std::time::Duration,
    ) -> std::io::Result<()> {
        let namespace = self.namespace.clone();
        let persist = |charge: &writ_managed_model::meter::FinalCharge| {
            self.record_final(charge.attempt(), charge.usage())
                .map(|_| ())
                .map_err(|error| match error {
                    StoreError::Conflict => std::io::ErrorKind::AlreadyExists.into(),
                    _ => std::io::Error::other(format!("meter persistence failed: {error:?}")),
                })
        };
        match namespace {
            Some(namespace) => writ_managed_model::meter::serve_bound_meter_ingest(
                peer,
                producer_uid,
                timeout,
                &namespace,
                persist,
            ),
            None => {
                writ_managed_model::meter::serve_meter_ingest(peer, producer_uid, timeout, persist)
            }
        }
    }

    /// Resolve the exact approved wire request. An absent attempt has no final
    /// reading, whereas a measured zero charge has a normal final response.
    pub fn reply(&self, request: &[u8]) -> Result<Option<String>, StoreError> {
        self.reply_lookup(&Lookup::decode(request)?)
    }

    fn reply_lookup(&self, request: &Lookup) -> Result<Option<String>, StoreError> {
        let attempt = request.attempt();
        let reply = lookup(&self.connection, attempt, sequence(attempt)?)?;
        if let Some(response) = &reply {
            read_charge(response.as_bytes(), attempt)?;
        }
        Ok(reply)
    }
}

pub(crate) fn sequence(attempt: TransportAttempt<'_>) -> Result<i64, ProtocolError> {
    i64::try_from(attempt.sequence).map_err(|_| ProtocolError::Identity)
}

fn lookup(
    connection: &Connection,
    attempt: TransportAttempt<'_>,
    sequence: i64,
) -> rusqlite::Result<Option<String>> {
    connection
        .query_row(
            "SELECT reply FROM writ_meter_final_v1
             WHERE request_id=?1 AND provider_id=?2 AND attempt=?3",
            params![attempt.request_id, attempt.provider_id, sequence],
            |row| row.get(0),
        )
        .optional()
}

pub(crate) fn require_durability(connection: &Connection) -> Result<(), StoreError> {
    if !connection.is_autocommit() {
        return Err(StoreError::Durability);
    }
    let journal_mode: String =
        connection.pragma_query_value(None, "journal_mode", |row| row.get(0))?;
    if !matches!(
        journal_mode.as_str(),
        "delete" | "truncate" | "persist" | "wal"
    ) {
        return Err(StoreError::Durability);
    }
    connection.pragma_update(None, "synchronous", "FULL")?;
    Ok(())
}
