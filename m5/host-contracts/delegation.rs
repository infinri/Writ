//! Draft lineage derivation from one consistent, trusted session-store view.

use std::collections::BTreeSet;

use writ_kernel::json::{self, obj, s, Digest, Value};

#[path = "delegation_lifecycle.rs"]
pub mod lifecycle;

const CONTRACT: &str = "writ-delegation-chain/2";
const MAX_MEMBERS: usize = 32;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SessionScope<'a> {
    pub tenant: &'a str,
    pub project: &'a str,
}

/// Exact reference to one generation of a trusted session.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SessionRef<'a> {
    pub id: &'a str,
    pub generation: u32,
}

/// Binding of a session admitted by the trusted service boundary.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SessionBinding<'a> {
    pub scope: SessionScope<'a>,
    pub session: SessionRef<'a>,
    pub principal: &'a str,
    pub agent: &'a str,
}

/// One authenticated lifecycle record from the same session-store snapshot.
/// The store keeps the identity and parent link immutable within a generation.
/// Rebinding either requires a new generation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SessionRecord<'a> {
    pub binding: SessionBinding<'a>,
    pub parent: Option<SessionRef<'a>>,
    pub active: bool,
}

/// The connection's session is the only anchor. Every ancestor comes from
/// the same trusted snapshot. A failed or ambiguous lookup returns None.
pub trait SessionSnapshot {
    fn lookup(&self, session: &str) -> Option<SessionRecord<'_>>;
}

#[derive(Debug, PartialEq, Eq)]
pub enum Delegation<'a> {
    Unavailable,
    Available(DelegationChain<'a>),
}

/// Derived root-to-leaf lineage for review and separation checks. A
/// fingerprint is a binding value for a future authenticated proof.
#[derive(Debug, PartialEq, Eq)]
pub struct DelegationChain<'a> {
    members: Vec<SessionRecord<'a>>,
    fingerprint: Digest,
}

impl<'a> DelegationChain<'a> {
    pub fn members(&self) -> &[SessionRecord<'a>] {
        &self.members
    }

    pub fn fingerprint(&self) -> &Digest {
        &self.fingerprint
    }
}

pub fn derive_delegation<'a>(
    connection: SessionBinding<'_>,
    snapshot: &'a impl SessionSnapshot,
) -> Delegation<'a> {
    let Some(chain) = derive_chain(connection, snapshot) else {
        return Delegation::Unavailable;
    };
    Delegation::Available(chain)
}

/// Rebuild lineage against the current trusted snapshot and compare the
/// fingerprint from an already authenticated request proof.
pub fn verify_delegation<'a>(
    connection: SessionBinding<'_>,
    snapshot: &'a impl SessionSnapshot,
    expected: &Digest,
) -> Delegation<'a> {
    match derive_chain(connection, snapshot) {
        Some(chain) if chain.fingerprint() == expected => Delegation::Available(chain),
        _ => Delegation::Unavailable,
    }
}

fn derive_chain<'a>(
    connection: SessionBinding<'_>,
    snapshot: &'a impl SessionSnapshot,
) -> Option<DelegationChain<'a>> {
    if !valid_label(connection.scope.tenant) || !valid_label(connection.scope.project) {
        return None;
    }
    let mut members = Vec::new();
    let mut seen = BTreeSet::new();
    let mut session = connection.session;
    loop {
        if !valid_label(session.id)
            || session.generation == 0
            || members.len() == MAX_MEMBERS
            || !seen.insert(session.id)
        {
            return None;
        }
        let record = snapshot.lookup(session.id)?;
        if !record.active
            || record.binding.scope != connection.scope
            || record.binding.session != session
            || !valid_label(record.binding.principal)
            || !valid_label(record.binding.agent)
            || (members.is_empty() && record.binding != connection)
        {
            return None;
        }
        members.push(record);
        let Some(parent) = record.parent else {
            break;
        };
        session = parent;
    }
    members.reverse();
    let payload = obj([
        ("contract", s(CONTRACT)),
        ("tenant", s(connection.scope.tenant)),
        ("project", s(connection.scope.project)),
        (
            "members",
            Value::Arr(members.iter().map(record_value).collect()),
        ),
    ]);
    let fingerprint = json::digest(&payload).ok()?;
    Some(DelegationChain {
        members,
        fingerprint,
    })
}

fn record_value(record: &SessionRecord<'_>) -> Value {
    obj([
        ("session", session_value(record.binding.session)),
        ("principal", s(record.binding.principal)),
        ("agent", s(record.binding.agent)),
        ("parent", record.parent.map_or(Value::Null, session_value)),
    ])
}

fn session_value(session: SessionRef<'_>) -> Value {
    obj([
        ("id", s(session.id)),
        ("generation", Value::Int(i64::from(session.generation))),
    ])
}

fn valid_label(value: &str) -> bool {
    !value.trim().is_empty() && value.len() <= 256 && !value.chars().any(char::is_control)
}

#[cfg(test)]
#[path = "delegation_tests.rs"]
mod tests;
