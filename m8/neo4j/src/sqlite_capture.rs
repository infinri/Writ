//! First-revision capture of independently sourced, advisory project knowledge.
use super::super::{valid_actor, RecordKind};
use super::correction::parse_candidate_for;
use super::{
    Change, ConsentedMemory, CorrectionEvidence, HeadBinding, Image, ImportMemory,
    SqliteAuthorityWriter, SqliteOperationReceipt,
};
use crate::{graph::digest_valid, Binding, GraphError};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeSet;

/// Payload-free evidence of the actual scoped steward commit, retained through erasure.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(in crate::sqlite_authority) struct CaptureEvent {
    pub memory_id: String,
    pub kind: RecordKind,
    pub evidence: String,
    pub actor: String,
    pub at: i64,
    pub admission_id: String,
    pub operation_id: String,
    pub committed_revision: i64,
}
impl CaptureEvent {
    pub(in crate::sqlite_authority) fn provenance(&self) -> Value {
        json!({"actor":self.actor,"at":self.at,"operation_id":self.operation_id,
               "committed_revision":self.committed_revision,"evidence":self.evidence})
    }

    pub(in crate::sqlite_authority) fn valid(&self, previous: i64, revision: i64) -> bool {
        [&self.memory_id, &self.admission_id, &self.operation_id]
            .into_iter()
            .all(|id| crate::graph::identifier(id))
            && valid_actor(&self.actor)
            && self.at >= 0
            && self
                .evidence
                .strip_prefix("sha256:")
                .is_some_and(digest_valid)
            && previous < self.committed_revision
            && self.committed_revision <= revision
    }
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum SourceRecord {
    Decision {
        rationale: String,
        affected_artifacts: Vec<String>,
        #[serde(rename = "reported_approval")]
        _approval: ApprovalStatus,
        evidence: Vec<String>,
    },
    Preference {
        subject_id: String,
        preference: String,
        evidence: Vec<String>,
    },
    ToolOutcome {
        tool: String,
        outcome: String,
        evidence: Vec<String>,
    },
    EvidenceObservation {
        observation: String,
        #[serde(rename = "reported_by")]
        _observer: Reporter,
        evidence: Vec<String>,
    },
    ArchitectureConstraint {
        constraint: String,
        owner: String,
        version: String,
        evidence: Vec<String>,
    },
    SessionNote {
        session_id: String,
        note: String,
        evidence: Vec<String>,
    },
    Experience {
        observation: String,
        outcome: String,
        #[serde(rename = "reported_by")]
        _observer: Reporter,
        evidence: Vec<String>,
    },
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum ApprovalStatus {
    Unreviewed,
    Pending,
    Approved,
    Rejected,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Reporter {
    Tool,
    User,
    IndependentObserver,
}

fn text(s: &str, bytes: usize) -> bool {
    !s.trim().is_empty()
        && s.len() <= bytes
        && !s.chars().any(|c| c.is_control() && c != '\n' && c != '\t')
}

/// A capture's authorized text is exactly the primary published document. Referenced
/// evidence is fenced in the same active M7 generation by the management consumer.
pub(super) fn references(memory: &ImportMemory) -> Result<Vec<String>, GraphError> {
    record_references(&memory.consent, &memory.text)
}

pub(in crate::sqlite_authority) fn record_references(
    c: &super::super::Consent,
    text_value: &str,
) -> Result<Vec<String>, GraphError> {
    let Some(kind) = c.record_kind else {
        return Ok(Vec::new());
    };
    if text_value.len() > 32_768
        || c.evidence.evidence_sha256.strip_prefix("sha256:") != Some(c.content_sha256.as_str())
    {
        return Err(GraphError::Contract);
    }
    let document: SourceRecord =
        serde_json::from_str(text_value).map_err(|_| GraphError::Contract)?;
    let links = match (kind, document) {
        (
            RecordKind::Decision,
            SourceRecord::Decision {
                rationale,
                affected_artifacts,
                evidence,
                ..
            },
        ) => {
            if !text(&rationale, 8192)
                || affected_artifacts.is_empty()
                || affected_artifacts.len() > 32
                || affected_artifacts.iter().any(|s| !text(s, 512))
                || affected_artifacts.iter().collect::<BTreeSet<_>>().len()
                    != affected_artifacts.len()
            {
                return Err(GraphError::Contract);
            }
            evidence
        }
        (
            RecordKind::Experience,
            SourceRecord::Experience {
                observation,
                outcome,
                evidence,
                ..
            },
        ) => {
            if !text(&observation, 8192) || !text(&outcome, 8192) {
                return Err(GraphError::Contract);
            }
            evidence
        }
        (
            RecordKind::Preference,
            SourceRecord::Preference {
                subject_id,
                preference,
                evidence,
            },
        ) if subject_id == c.subject_id && text(&preference, 8192) => evidence,
        (
            RecordKind::ToolOutcome,
            SourceRecord::ToolOutcome {
                tool,
                outcome,
                evidence,
            },
        ) if text(&tool, 256) && text(&outcome, 8192) => evidence,
        (
            RecordKind::EvidenceObservation,
            SourceRecord::EvidenceObservation {
                observation,
                evidence,
                ..
            },
        ) if text(&observation, 8192) => evidence,
        (
            RecordKind::ArchitectureConstraint,
            SourceRecord::ArchitectureConstraint {
                constraint,
                owner,
                version,
                evidence,
            },
        ) if text(&constraint, 8192) && text(&owner, 256) && text(&version, 128) => evidence,
        (
            RecordKind::SessionNote,
            SourceRecord::SessionNote {
                session_id,
                note,
                evidence,
            },
        ) if crate::graph::identifier(&session_id) && text(&note, 8192) => evidence,
        _ => return Err(GraphError::Contract),
    };
    if links.is_empty()
        || links.len() > 32
        || links.iter().any(|id| {
            id == &c.evidence.evidence_sha256
                || !id.strip_prefix("sha256:").is_some_and(digest_valid)
        })
        || links.iter().collect::<BTreeSet<_>>().len() != links.len()
    {
        return Err(GraphError::Contract);
    }
    Ok(links)
}

pub(super) fn note_session(memory: &ImportMemory) -> Result<String, GraphError> {
    match serde_json::from_str(&memory.text).map_err(|_| GraphError::Contract)? {
        SourceRecord::SessionNote { session_id, .. } => Ok(session_id),
        _ => Err(GraphError::Contract),
    }
}

fn payload(record: &ImportMemory) -> Value {
    json!({"consent":record.consent,"retained_until":record.retained_until})
}

fn window(record: &ImportMemory, at: i64) -> Result<i64, GraphError> {
    let c = &record.consent;
    let end = c.expires_at.min(record.retained_until);
    if (c.granted_at.max(c.evidence.observed_at)..end).contains(&at) {
        Ok(end)
    } else {
        Err(GraphError::Unauthorized)
    }
}

fn new_head(image: &Image, record: &ImportMemory) -> Result<(), GraphError> {
    let c = &record.consent;
    if image.deleted.contains(&c.memory_id)
        || image.deleted_consents.contains(&c.consent_id)
        || image.revoked.iter().any(|(id, _)| id == &c.consent_id)
        || c.expires_at.min(record.retained_until) <= image.purged_through
        || image
            .memories
            .iter()
            .map(|m| &m.consent)
            .chain(image.expired.iter().map(|(c, _)| c))
            .any(|old| old.memory_id == c.memory_id || old.consent_id == c.consent_id)
    {
        return Err(GraphError::RevisionConflict);
    }
    Ok(())
}

fn check_admission(
    db: &Connection,
    binding: &Binding,
    id: &str,
    record: &ImportMemory,
) -> Result<(), GraphError> {
    let receipt = super::load_receipt(db, binding, id)?.ok_or(GraphError::Unauthorized)?;
    let expected = super::request_fingerprint(
        &binding.scope,
        &binding.store_id,
        "admit_capture",
        receipt.binding.revision,
        id,
        payload(record),
    )?;
    if expected == receipt.fingerprint {
        Ok(())
    } else {
        Err(GraphError::Unauthorized)
    }
}

impl SqliteAuthorityWriter {
    fn initial_record(&self, request: &ConsentedMemory<'_>) -> Result<ImportMemory, GraphError> {
        let record = parse_candidate_for(self, request, true)?;
        if record.consent.record_kind.is_none() {
            return Err(GraphError::Contract);
        }
        Ok(record)
    }

    /// Exact observation and referenced digests to fence through the capture.
    pub fn capture_evidence(
        &self,
        request: &ConsentedMemory<'_>,
    ) -> Result<CorrectionEvidence, GraphError> {
        let record = self.initial_record(request)?;
        let references = references(&record)?;
        let evidence = record.consent.evidence;
        Ok(CorrectionEvidence {
            source_id: evidence.source_id,
            digest: evidence.evidence_sha256,
            observed_at: evidence.observed_at as u64,
            references,
        })
    }

    /// The trusted consent import owner admits a subject's exact first revision.
    /// This operation is intentionally absent from management's steward surface.
    pub fn admit_capture(
        &self,
        revision: i64,
        request: &ConsentedMemory<'_>,
        at: i64,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        let record = self.initial_record(request)?;
        window(&record, at)?;
        self.mutate(
            "admit_capture",
            revision,
            request.admission_id,
            payload(&record),
            None,
            |_, binding, image| {
                super::require_revision(binding, revision)?;
                self.check_session_retention(&record)?;
                new_head(image, &record)?;
                Ok(Change::Retain(binding.revision))
            },
        )
    }

    /// Revoke a previously admitted initial consent, including before the first capture.
    pub fn withdraw_capture(
        &self,
        revision: i64,
        request: &ConsentedMemory<'_>,
        operation: &str,
        at: i64,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        let record = self.initial_record(request)?;
        let consent = &record.consent;
        if at < consent.granted_at {
            return Err(GraphError::Contract);
        }
        self.mutate(
            "withdraw_capture",
            revision,
            operation,
            json!({"admission":request.admission_id,"consent_id":consent.consent_id,"at":at}),
            None,
            |db, binding, image| {
                super::require_revision(binding, revision)?;
                check_admission(db, binding, request.admission_id, &record)?;
                if image.deleted_consents.contains(&consent.consent_id)
                    || image
                        .revoked
                        .iter()
                        .any(|(id, _)| id == &consent.consent_id)
                {
                    return Ok(Change::Retain(binding.revision));
                }
                if image.memories.iter().any(|m| &m.consent == consent)
                    || image.expired.iter().any(|(c, _)| c == consent)
                {
                    image.revoked.push((consent.consent_id.clone(), at));
                } else {
                    image.deleted_consents.push(consent.consent_id.clone());
                    image.deleted_consents.sort();
                }
                Ok(Change::Update)
            },
        )
    }

    /// Show the admitted record and its current revision before the steward confirms.
    pub fn preview_capture(
        &self,
        request: &ConsentedMemory<'_>,
        at: i64,
    ) -> Result<Value, GraphError> {
        let record = self.initial_record(request)?;
        self.check_session_retention(&record)?;
        let c = &record.consent;
        self.authority.with_verified_state(&self.authority.scope, at, |db,index,raw,_| {
            let image: Image = serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
            window(&record, at)?;
            new_head(&image,&record)?;
            check_admission(db, &index.binding, request.admission_id, &record)?;
            Ok(json!({"memory_id":c.memory_id,"record_kind":c.record_kind, "knowledge_class":c.reported_class(), "expected_revision":index.binding.revision,
                "head_revision":0, "evidence_sha256":c.evidence.evidence_sha256,"provenance":c.evidence,
                "consent_id":c.consent_id, "retained_until":record.retained_until, "admission_id":request.admission_id,
                "evidence_links":references(&record)?}))
        })
    }

    /// Commit under the scoped steward and published-evidence fences.
    pub fn capture_memory(
        &self,
        request: &ConsentedMemory<'_>,
        expected: &HeadBinding<'_>,
        actor: &str,
        operation: &str,
        clock: &dyn Fn() -> Result<i64, GraphError>,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        let record = self.initial_record(request)?;
        if !valid_actor(actor)
            || expected.head_revision != 0
            || expected.evidence_sha256 != record.consent.evidence.evidence_sha256
        {
            return Err(GraphError::Contract);
        }
        let last_time = std::cell::Cell::new(clock()?);
        let verify = || {
            let at = clock()?;
            if at < last_time.get() {
                return Err(GraphError::Unauthorized);
            }
            window(&record, at)?;
            last_time.set(at);
            Ok(())
        };
        let body =
            json!({"actor":actor,"admission":request.admission_id,"record":payload(&record)});
        self.mutate(
            "capture",
            expected.expected_revision,
            operation,
            body,
            Some(&verify),
            |tx, binding, image| {
                super::require_revision(binding, expected.expected_revision)?;
                verify()?;
                self.check_session_retention(&record)?;
                new_head(image, &record)?;
                check_admission(tx, binding, request.admission_id, &record)?;
                image.capture_history.push(CaptureEvent {
                    memory_id: record.consent.memory_id.clone(),
                    kind: record.consent.record_kind.ok_or(GraphError::Contract)?,
                    evidence: record.consent.evidence.evidence_sha256.clone(),
                    actor: actor.into(),
                    at: last_time.get(),
                    admission_id: request.admission_id.into(),
                    operation_id: operation.into(),
                    committed_revision: binding
                        .revision
                        .checked_add(1)
                        .ok_or(GraphError::Unavailable)?,
                });
                image.memories.push(ImportMemory {
                    consent: record.consent.clone(),
                    text: record.text.clone(),
                    retained_until: record.retained_until,
                });
                Ok(Change::Update)
            },
        )
    }
}
