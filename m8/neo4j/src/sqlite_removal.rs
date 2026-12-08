//! Two-phase removal at the single-scope Recall authority.
use super::super::{valid_actor, Consent};
use super::{delete_lineage, Change, Image, SqliteAuthorityWriter, SqliteOperationReceipt};
use crate::{graph::identifier, GraphError};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const GRACE: i64 = 7 * 24 * 60 * 60;

/// Phase of an operator's two-phase removal.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum RemovalStep {
    /// Exclude the memory and start the undo window.
    Schedule,
    /// Remove the pending removal before the deadline.
    Undo,
    /// Permanently remove the authorized lineage after its deadline.
    Finalize,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(in crate::sqlite_authority) struct RemovalEvent {
    pub memory_id: String,
    pub head_revision: i64,
    pub evidence_sha256: String,
    pub step: RemovalStep,
    pub actor: String,
    pub at: i64,
    pub delete_after: i64,
    pub committed_revision: i64,
    pub operation_id: String,
}

pub(in crate::sqlite_authority) fn pending_removals(
    events: &[RemovalEvent],
    revision: i64,
) -> Result<HashMap<&str, &RemovalEvent>, GraphError> {
    let mut pending: HashMap<&str, &RemovalEvent> = HashMap::new();
    let mut deleted = HashSet::new();
    let mut ops = HashSet::new();
    let mut previous = 0;
    for event in events {
        let id = event.memory_id.as_str();
        if !identifier(id)
            || event.head_revision <= 0
            || event.at < 0
            || !valid_actor(&event.actor)
            || !identifier(&event.operation_id)
            || !ops.insert(event.operation_id.as_str())
            || !event
                .evidence_sha256
                .strip_prefix("sha256:")
                .is_some_and(crate::graph::digest_valid)
            || event.committed_revision <= previous
            || event.committed_revision > revision
            || deleted.contains(id)
        {
            return Err(GraphError::Unavailable);
        }
        previous = event.committed_revision;
        match event.step {
            RemovalStep::Schedule => {
                if event.at.checked_add(GRACE) != Some(event.delete_after)
                    || pending.insert(id, event).is_some()
                {
                    return Err(GraphError::Unavailable);
                }
            }
            RemovalStep::Undo | RemovalStep::Finalize => {
                let prior = pending.remove(id).ok_or(GraphError::Unavailable)?;
                if prior.delete_after != event.delete_after
                    || prior.at > event.at
                    || prior.head_revision != event.head_revision
                    || prior.evidence_sha256 != event.evidence_sha256
                    || (event.step == RemovalStep::Finalize) != (event.at >= event.delete_after)
                {
                    return Err(GraphError::Unavailable);
                }
                if event.step == RemovalStep::Finalize {
                    deleted.insert(id);
                }
            }
        }
    }
    Ok(pending)
}

/// The exact lineage and receipt fields shown to the operator.
pub struct RemovalRequest<'a> {
    /// Phase being confirmed.
    pub step: RemovalStep,
    /// Scoped memory id.
    pub memory_id: &'a str,
    /// Authority revision from preview.
    pub expected_revision: i64,
    /// Immutable head revision from preview.
    pub head_revision: i64,
    /// Immutable evidence digest bound to the head.
    pub evidence_sha256: &'a str,
}

struct Plan<'a> {
    head: &'a Consent,
    until: i64,
    due: i64,
    earliest: i64,
    latest: i64,
}

fn plan<'a>(
    state: &'a Image,
    revision: i64,
    id: &str,
    step: RemovalStep,
    at: i64,
) -> Result<Plan<'a>, GraphError> {
    if !identifier(id) || at < 0 {
        return Err(GraphError::Contract);
    }
    let (head, until) = state
        .memories
        .iter()
        .map(|m| (&m.consent, m.retained_until))
        .chain(state.expired.iter().map(|(c, r)| (c, *r)))
        .filter(|(c, _)| c.memory_id == id)
        .max_by_key(|(c, _)| c.revision)
        .ok_or(GraphError::Unavailable)?;
    let end = head.expires_at.min(until).min(
        state
            .revoked
            .iter()
            .find(|(k, _)| k == &head.consent_id)
            .map_or(i64::MAX, |(_, r)| *r),
    );
    let start = head.granted_at.max(head.evidence.observed_at);
    let states = pending_removals(&state.removal_history, revision)?;
    let pending = states.get(id);
    let (due, earliest, latest) = match step {
        RemovalStep::Schedule if pending.is_none() && (start..end).contains(&at) => (
            at.checked_add(GRACE).ok_or(GraphError::Contract)?,
            start,
            end,
        ),
        RemovalStep::Undo | RemovalStep::Finalize => {
            let prior = pending.ok_or(GraphError::Contract)?;
            if prior.head_revision != head.revision
                || prior.evidence_sha256 != head.evidence.evidence_sha256
            {
                return Err(GraphError::RevisionConflict);
            }
            if step == RemovalStep::Undo {
                (
                    prior.delete_after,
                    prior.at.max(start),
                    prior.delete_after.min(end),
                )
            } else {
                (prior.delete_after, prior.delete_after, i64::MAX)
            }
        }
        _ => return Err(GraphError::Contract),
    };
    if !(earliest..latest).contains(&at) {
        return Err(GraphError::Contract);
    }
    Ok(Plan {
        head,
        until,
        due,
        earliest,
        latest,
    })
}

impl SqliteAuthorityWriter {
    /// Returns current lineage, impact and grace information without writing.
    pub fn preview_removal(
        &self,
        id: &str,
        step: RemovalStep,
        now: i64,
    ) -> Result<Value, GraphError> {
        self.authority.with_verified_state(&self.authority.scope,now,|_,index,raw,_|{
            let image:Image=serde_json::from_str(raw).map_err(|_|GraphError::Unavailable)?;
            let selected=plan(&image,index.binding.revision,id,step,now)?;
            Ok(json!({"memory_id":id,"phase":step,"expected_revision":index.binding.revision,
                "head_revision":selected.head.revision,"evidence_sha256":selected.head.evidence.evidence_sha256,
                "delete_after":selected.due,"retained_until":selected.until,
                "payload_revisions":image.memories.iter().filter(|m|m.consent.memory_id==id).count(),
                "incident_edges":image.edges.iter().filter(|edge|edge.origin==id||edge.target==id).count()}))
        })
    }

    /// Commits a scoped removal phase with the authority and grant fence held.
    pub fn remove_memory(
        &self,
        request: &RemovalRequest<'_>,
        actor: &str,
        operation: &str,
        current_time: &dyn Fn() -> Result<i64, GraphError>,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        if !valid_actor(actor)
            || !identifier(request.memory_id)
            || request.head_revision <= 0
            || !request
                .evidence_sha256
                .strip_prefix("sha256:")
                .is_some_and(crate::graph::digest_valid)
        {
            return Err(GraphError::Contract);
        }
        let window = std::cell::Cell::new(None);
        let check = || {
            let at = current_time()?;
            if at < 0
                || window
                    .get()
                    .is_some_and(|(start, end)| at < start || at >= end)
            {
                Err(GraphError::Unauthorized)
            } else {
                Ok(())
            }
        };
        self.mutate(
            "managed_removal",
            request.expected_revision,
            operation,
            json!({"memory_id":request.memory_id,"head_revision":request.head_revision,
                   "evidence_sha256":request.evidence_sha256,"actor":actor,"phase":request.step}),
            Some(&check),
            |_, binding, state| {
                if binding.revision != request.expected_revision {
                    return Err(GraphError::RevisionConflict);
                }
                let at = current_time()?;
                let selected = plan(state, binding.revision, request.memory_id, request.step, at)?;
                if selected.head.revision != request.head_revision
                    || selected.head.evidence.evidence_sha256 != request.evidence_sha256
                {
                    return Err(GraphError::RevisionConflict);
                }
                let due = selected.due;
                window.set(Some((selected.earliest.max(at), selected.latest)));
                if request.step == RemovalStep::Finalize {
                    delete_lineage(state, request.memory_id)?;
                }
                state.removal_history.push(RemovalEvent {
                    memory_id: request.memory_id.to_owned(),
                    head_revision: request.head_revision,
                    evidence_sha256: request.evidence_sha256.to_owned(),
                    step: request.step,
                    actor: actor.to_owned(),
                    at,
                    delete_after: due,
                    operation_id: operation.to_owned(),
                    committed_revision: binding
                        .revision
                        .checked_add(1)
                        .ok_or(GraphError::Unavailable)?,
                });
                Ok(Change::Update)
            },
        )
    }
}
