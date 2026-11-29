//! Draft replay rules for one scope's ordered, trusted lifecycle records.
//! The caller provides the high-water mark and rows from the same snapshot.

use std::collections::BTreeMap;

use super::{
    derive_delegation, valid_label, Delegation, SessionBinding, SessionRecord, SessionRef,
    SessionScope, SessionSnapshot, MAX_MEMBERS,
};

/// One lifecycle record, scoped and ordered by the trusted store.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Row<'a> {
    pub revision: u64,
    pub scope: SessionScope<'a>,
    pub transition: Transition<'a>,
}

/// Register an exact generation or close that same generation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Transition<'a> {
    Open {
        binding: SessionBinding<'a>,
        parent: Option<SessionRef<'a>>,
    },
    Close(SessionRef<'a>),
}

#[derive(Debug, PartialEq, Eq)]
pub enum ReplayError {
    Scope,
    Revision,
    Capacity,
    Binding,
    Transition,
    Parent,
}

/// The latest generation for each session ID in a consistent scope view.
pub struct Snapshot<'a> {
    records: BTreeMap<&'a str, SessionRecord<'a>>,
}

impl<'a> Snapshot<'a> {
    /// Replay exact revisions 1 through the snapshot's high-water mark.
    /// The record budget is supplied independently of the stored rows.
    pub fn replay(
        scope: SessionScope<'a>,
        through: u64,
        max_records: u64,
        rows: impl IntoIterator<Item = Row<'a>>,
    ) -> Result<Self, ReplayError> {
        if through > max_records {
            return Err(ReplayError::Capacity);
        }
        if !valid_label(scope.tenant) || !valid_label(scope.project) {
            return Err(ReplayError::Scope);
        }
        let mut snapshot = Self {
            records: BTreeMap::new(),
        };
        let mut revision = 0u64;
        for row in rows {
            if revision >= through || row.revision != revision + 1 {
                return Err(ReplayError::Revision);
            }
            if row.scope != scope {
                return Err(ReplayError::Scope);
            }
            match row.transition {
                Transition::Open { binding, parent } => snapshot.open(scope, binding, parent)?,
                Transition::Close(session) => snapshot.close(session)?,
            }
            revision = row.revision;
        }
        if revision != through {
            return Err(ReplayError::Revision);
        }
        Ok(snapshot)
    }

    fn open(
        &mut self,
        scope: SessionScope<'_>,
        binding: SessionBinding<'a>,
        parent: Option<SessionRef<'a>>,
    ) -> Result<(), ReplayError> {
        let session = binding.session;
        if binding.scope != scope
            || !valid_label(session.id)
            || !valid_label(binding.principal)
            || !valid_label(binding.agent)
        {
            return Err(ReplayError::Binding);
        }
        match self.records.get(session.id) {
            None if session.generation > 0 => {}
            Some(previous)
                if !previous.active && previous.binding.session.generation < session.generation => {
            }
            _ => return Err(ReplayError::Transition),
        }
        if let Some(parent) = parent {
            let row = self.records.get(parent.id).ok_or(ReplayError::Parent)?;
            if parent != row.binding.session {
                return Err(ReplayError::Parent);
            }
            match derive_delegation(row.binding, self) {
                Delegation::Available(chain) if chain.members().len() < MAX_MEMBERS => {}
                _ => return Err(ReplayError::Parent),
            }
        }
        self.records.insert(
            session.id,
            SessionRecord {
                binding,
                parent,
                active: true,
            },
        );
        Ok(())
    }

    fn close(&mut self, session: SessionRef<'_>) -> Result<(), ReplayError> {
        let existing = self
            .records
            .get_mut(session.id)
            .filter(|row| row.active && row.binding.session == session)
            .ok_or(ReplayError::Transition)?;
        existing.active = false;
        Ok(())
    }
}

impl SessionSnapshot for Snapshot<'_> {
    fn lookup(&self, session: &str) -> Option<SessionRecord<'_>> {
        self.records.get(session).copied()
    }
}

#[cfg(test)]
#[path = "delegation_lifecycle_tests.rs"]
mod tests;
