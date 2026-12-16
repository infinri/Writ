//! Successor admission by the existing consent import owner, and separate steward consumption.
use super::super::{valid_actor, Consent, RecordKind};
use super::{
    eligible_head, load_receipt, Change, Image, ImportMemory, SqliteAuthorityWriter,
    SqliteOperationReceipt,
};
use crate::{
    graph::{digest_valid, identifier},
    Binding, GraphError,
};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(in crate::sqlite_authority) struct CorrectionEvent {
    pub memory_id: String,
    pub predecessor_revision: i64,
    pub successor_revision: i64,
    pub parent_evidence: String,
    pub successor_evidence: String,
    pub actor: String,
    pub at: i64,
    pub admission_id: String,
    pub operation_id: String,
    pub committed_revision: i64,
}
impl CorrectionEvent {
    pub(in crate::sqlite_authority) fn valid(&self, previous: i64, revision: i64) -> bool {
        identifier(&self.memory_id)
            && self.predecessor_revision > 0
            && self.predecessor_revision.checked_add(1) == Some(self.successor_revision)
            && [&self.parent_evidence, &self.successor_evidence]
                .into_iter()
                .all(|s| s.strip_prefix("sha256:").is_some_and(digest_valid))
            && valid_actor(&self.actor)
            && identifier(&self.admission_id)
            && identifier(&self.operation_id)
            && self.at >= 0
            && previous < self.committed_revision
            && self.committed_revision <= revision
    }
}

/// Source observation to verify in the pinned active M7 evidence generation.
pub struct CorrectionEvidence {
    /// Origin of the successor's evidence.
    pub source_id: String,
    /// Immutable M7 evidence reference.
    pub digest: String,
    /// Exact observed time recorded by the source.
    pub observed_at: u64,
    /// Additional evidence linked by a typed project record.
    pub references: Vec<String>,
}

/// Exact content-bound consent and source document presented by a steward.
pub struct ConsentedMemory<'a> {
    /// Original memory lineage.
    pub memory_id: &'a str,
    /// Immutable admission receipt id from the authorized consent producer.
    pub admission_id: &'a str,
    /// Serialized memory with the exact consent, retention deadline and source text.
    pub candidate: &'a str,
}

/// An independently consented successor to an existing head.
pub type CorrectionRequest<'a> = ConsentedMemory<'a>;

pub(super) fn parse_candidate_for(
    writer: &SqliteAuthorityWriter,
    request: &CorrectionRequest<'_>,
    initial: bool,
) -> Result<ImportMemory, GraphError> {
    if request.candidate.len() as u64 > writer.authority.max_state_bytes as u64
        || !identifier(request.admission_id)
    {
        return Err(GraphError::Contract);
    }
    let m: ImportMemory =
        serde_json::from_str(request.candidate).map_err(|_| GraphError::Contract)?;
    let c = &m.consent;
    if c.scope != writer.authority.scope
        || !identifier(request.memory_id)
        || c.memory_id != request.memory_id
        || !identifier(&c.consent_id)
        || !identifier(&c.subject_id)
        || !c.evidence.valid()
        || !c.valid_class()
        || (c.record_kind == Some(RecordKind::SessionNote) && m.retained_until > c.expires_at)
        || (if initial {
            c.revision != 1
        } else {
            c.revision <= 1
        })
        || !digest_valid(&c.content_sha256)
        || m.text.is_empty()
        || !super::super::matches_digest(&Sha256::digest(m.text.as_bytes()), &c.content_sha256)
        || c.granted_at < 0
        || c.granted_at >= c.expires_at
        || m.retained_until <= c.evidence.observed_at.max(c.granted_at)
        || c.confidence_basis_points.is_some_and(|s| s > 10000)
    {
        return Err(GraphError::Contract);
    }
    super::capture::references(&m)?;
    Ok(m)
}

fn parse_candidate(
    writer: &SqliteAuthorityWriter,
    request: &CorrectionRequest<'_>,
) -> Result<ImportMemory, GraphError> {
    parse_candidate_for(writer, request, false)
}

fn predecessor<'a>(image: &'a Image, candidate: &Consent) -> Result<&'a Consent, GraphError> {
    image
        .memories
        .iter()
        .map(|m| &m.consent)
        .chain(image.expired.iter().map(|(c, _)| c))
        .find(|p| {
            p.memory_id == candidate.memory_id
                && p.revision == candidate.revision - 1
                && p.subject_id == candidate.subject_id
                && p.record_kind == candidate.record_kind
                && p.evidence.observed_at <= candidate.evidence.observed_at
        })
        .ok_or(GraphError::RevisionConflict)
}

fn payload(parent: &Consent, candidate: &ImportMemory) -> Value {
    json!({"parent_revision":parent.revision,"parent_content_sha256":parent.content_sha256,
           "parent_evidence":parent.evidence,"consent":candidate.consent,"retained_until":candidate.retained_until})
}

fn admit_head<'a>(
    image: &'a Image,
    next: &ImportMemory,
    at: i64,
) -> Result<(&'a Consent, i64), GraphError> {
    let (current, end) = eligible_head(image, &next.consent.memory_id, true, at)?;
    let parent = predecessor(image, &next.consent)?;
    let c = &next.consent;
    if (c.record_kind == Some(RecordKind::SessionNote)
        && (c.expires_at > parent.expires_at
            || next.retained_until > current.retained_until
            || super::capture::note_session(current)? != super::capture::note_session(next)?))
        || current.consent != *parent
        || image.deleted_consents.contains(&c.consent_id)
        || image
            .memories
            .iter()
            .map(|m| &m.consent)
            .chain(image.expired.iter().map(|(c, _)| c))
            .any(|old| old.consent_id == c.consent_id)
    {
        return Err(GraphError::RevisionConflict);
    }
    let latest = end.min(c.expires_at).min(next.retained_until);
    if !(c.granted_at.max(c.evidence.observed_at)..latest).contains(&at) {
        return Err(GraphError::Unavailable);
    }
    Ok((parent, latest))
}

fn check_admission(
    db: &Connection,
    binding: &Binding,
    request: &CorrectionRequest<'_>,
    parent: &Consent,
    next: &ImportMemory,
) -> Result<(), GraphError> {
    let receipt =
        load_receipt(db, binding, request.admission_id)?.ok_or(GraphError::Unauthorized)?;
    let expected = super::request_fingerprint(
        &binding.scope,
        &binding.store_id,
        "admit_successor",
        receipt.binding.revision,
        request.admission_id,
        payload(parent, next),
    )?;
    if expected != receipt.fingerprint {
        return Err(GraphError::Unauthorized);
    }
    Ok(())
}

impl SqliteAuthorityWriter {
    /// Extract the exact observation the management adapter must fence before preview or commit.
    pub fn correction_evidence(
        &self,
        request: &CorrectionRequest<'_>,
    ) -> Result<CorrectionEvidence, GraphError> {
        let record = parse_candidate(self, request)?;
        let references = super::capture::references(&record)?;
        let evidence = record.consent.evidence;
        Ok(CorrectionEvidence {
            references,
            source_id: evidence.source_id,
            digest: evidence.evidence_sha256,
            observed_at: u64::try_from(evidence.observed_at).map_err(|_| GraphError::Contract)?,
        })
    }

    /// Trusted consent-import port. The upstream producer has independently verified the new
    /// consent before invoking this method. Management has no operation that can issue this receipt.
    /// Admission commits only the fingerprint, and never publishes the proposed text.
    pub fn admit_correction(
        &self,
        expected_revision: i64,
        request: &CorrectionRequest<'_>,
        at: i64,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        let next = parse_candidate(self, request)?;
        let body =
            self.authority
                .with_verified_state(&self.authority.scope, at, |_, _, raw, _| {
                    let image: Image =
                        serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
                    Ok(payload(predecessor(&image, &next.consent)?, &next))
                })?;
        self.mutate(
            "admit_successor",
            expected_revision,
            request.admission_id,
            body,
            None,
            |_, binding, image| {
                super::require_revision(binding, expected_revision)?;
                self.check_session_retention(&next)?;
                admit_head(image, &next, at)?;
                Ok(Change::Retain(binding.revision))
            },
        )
    }

    /// Withdraw an admitted successor. Before use its consent id becomes an irrevocable
    /// tombstone. After use the normal consent revocation excludes the current head.
    pub fn withdraw_correction(
        &self,
        expected_revision: i64,
        request: &CorrectionRequest<'_>,
        operation_id: &str,
        at: i64,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        let next = parse_candidate(self, request)?;
        let c = &next.consent;
        if at < c.granted_at {
            return Err(GraphError::Contract);
        }
        self.mutate(
            "withdraw_successor",
            expected_revision,
            operation_id,
            json!({"consent_id":c.consent_id,"admission_id":request.admission_id,"at":at}),
            None,
            |db, binding, image| {
                super::require_revision(binding, expected_revision)?;
                check_admission(db, binding, request, predecessor(image, c)?, &next)?;
                if image.deleted_consents.contains(&c.consent_id)
                    || image.revoked.iter().any(|(id, _)| id == &c.consent_id)
                {
                    return Ok(Change::Retain(binding.revision));
                }
                if image
                    .memories
                    .iter()
                    .map(|m| &m.consent)
                    .chain(image.expired.iter().map(|(c, _)| c))
                    .any(|prior| prior == c)
                {
                    image.revoked.push((c.consent_id.clone(), at));
                } else {
                    image.deleted_consents.push(c.consent_id.clone());
                    image.deleted_consents.sort();
                }
                Ok(Change::Update)
            },
        )
    }

    /// Read the reviewed successor and original evidence binding without publishing the new head.
    pub fn preview_correction(
        &self,
        request: &CorrectionRequest<'_>,
        at: i64,
    ) -> Result<Value, GraphError> {
        let next = parse_candidate(self, request)?;
        self.check_session_retention(&next)?;
        self.authority
            .with_verified_state(&self.authority.scope, at, |db, index, raw, _| {
                let image: Image =
                    serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
                let (parent, _) = admit_head(&image, &next, at)?;
                check_admission(db, &index.binding, request, parent, &next)?;
                Ok(json!({
                    "memory_id": parent.memory_id,
                    "expected_revision": index.binding.revision,
                    "head_revision": parent.revision,
                    "evidence_sha256": parent.evidence.evidence_sha256,
                    "successor_revision": next.consent.revision,
                    "successor_evidence": next.consent.evidence,
                    "successor_content_sha256": next.consent.content_sha256,
                    "admission_id": request.admission_id,
                    "consent_id": next.consent.consent_id,
                    "retained_until": next.retained_until
                }))
            })
    }

    /// Publish a correction while the caller holds the authorized steward and M7 source guards.
    pub fn correct_memory(
        &self,
        request: &CorrectionRequest<'_>,
        binding: &super::HeadBinding<'_>,
        actor: &str,
        operation_id: &str,
        clock: &dyn Fn() -> Result<i64, GraphError>,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        if !valid_actor(actor) {
            return Err(GraphError::Contract);
        }
        let next = parse_candidate(self, request)?;
        let window = std::cell::Cell::new(None);
        let check = || {
            let at = clock()?;
            if at < 0 || window.get().is_some_and(|(s, e)| at < s || at >= e) {
                Err(GraphError::Unauthorized)
            } else {
                Ok(())
            }
        };
        let body = json!({
            "actor": actor,
            "admission_id": request.admission_id,
            "memory_id": request.memory_id,
            "parent_revision": binding.head_revision,
            "parent_evidence": binding.evidence_sha256,
            "consent": next.consent,
            "retained_until": next.retained_until
        });
        self.mutate(
            "correct",
            binding.expected_revision,
            operation_id,
            body,
            Some(&check),
            |tx, current, image| {
                super::require_revision(current, binding.expected_revision)?;
                let at = clock()?;
                self.check_session_retention(&next)?;
                let (parent, end) = admit_head(image, &next, at)?;
                if binding.head_revision != parent.revision
                    || binding.evidence_sha256 != parent.evidence.evidence_sha256
                {
                    return Err(GraphError::RevisionConflict);
                }
                check_admission(tx, current, request, parent, &next)?;
                window.set(Some((at, end)));
                let event = CorrectionEvent {
                    memory_id: parent.memory_id.clone(),
                    predecessor_revision: parent.revision,
                    successor_revision: next.consent.revision,
                    parent_evidence: parent.evidence.evidence_sha256.clone(),
                    successor_evidence: next.consent.evidence.evidence_sha256.clone(),
                    actor: actor.into(),
                    at,
                    admission_id: request.admission_id.into(),
                    operation_id: operation_id.into(),
                    committed_revision: current
                        .revision
                        .checked_add(1)
                        .ok_or(GraphError::Unavailable)?,
                };
                image.memories.push(next);
                image.correction_history.push(event);
                Ok(Change::Update)
            },
        )
    }
}
