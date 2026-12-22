//! The configured session owner supplies the bounded set of original signatures
//! and holds each independently authenticated service connection and issuer head.
use super::*;
use std::collections::BTreeMap;
use writ_broker::approval::SignoffExclusions;
use writ_broker::clock::FixedClock;
use writ_broker::human::SubjectId;

/// One source of an exact human signoff, supplied by trusted service integration.
pub struct SignoffWitness<'a> {
    /// Signoff whose source set this connection belongs to.
    pub signoff_id: String,
    /// Exact host-signed delegated envelope.
    pub envelope: Value,
    /// Original host seal on the envelope.
    pub host_seal: Value,
    /// Original issuer attestation on the request and chain.
    pub issuer_seal: Value,
    /// Held connection and current issuer head. Historical evidence permits terminal retry only.
    pub current: Option<Box<dyn CurrentSession + 'a>>,
    /// The service's admitted key source. PostgreSQL checks the exact material.
    pub keys: &'a dyn KeySource,
}

pub(in crate::ledger) fn witnesses<'a>(
    source: Option<&'a dyn SessionSource>,
    ids: &[&str],
) -> Result<Vec<SignoffWitness<'a>>, Refusal> {
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    let Some(source) = source else {
        return Ok(Vec::new());
    };
    let group = source.signoff_witnesses(ids)?;
    if group.iter().any(|w| !ids.contains(&w.signoff_id.as_str())) {
        return Err(Refusal::Approval(
            writ_broker::approval::ApprovalCode::SeparationViolated,
        ));
    }
    Ok(group)
}

impl SessionPresenter<'_> {
    pub(in crate::ledger) fn signoff_document(&self) -> Result<Value, StoreError> {
        signoff_document(self.envelope, self.host_seal, self.issuer_seal)
    }
}

fn signoff_document(
    envelope: &Value,
    host_seal: &Value,
    issuer_seal: &Value,
) -> Result<Value, StoreError> {
    let signatures = digest(&obj([
        ("adapter", host_seal.clone()),
        ("issuer", issuer_seal.clone()),
    ]))?;
    Ok(obj([
        ("contract", s("writ-signoff-source/1")),
        ("lineage", SessionPresenter::envelope_lineage(envelope)?),
        ("signatures", s(signatures.as_str())),
    ]))
}

pub(in crate::ledger) fn source_documents(
    ledger: &PostgresLedger,
    tx: &mut Transaction<'_>,
    id: &str,
    group: &[SignoffWitness<'_>],
    now: Timestamp,
    replay: bool,
) -> Result<BTreeMap<String, Value>, StoreError> {
    let clock = FixedClock::new(now);
    let mut docs = BTreeMap::new();
    for w in group.iter().filter(|w| w.signoff_id == id) {
        let fingerprint = if replay {
            // The terminal human assertion is reverified against the signed context.
            digest(&w.envelope)?.as_str().to_owned()
        } else {
            let proof = SessionPresenter {
                current: w.current.as_deref().ok_or_else(invalid)?,
                envelope: &w.envelope,
                host_seal: &w.host_seal,
                issuer_seal: &w.issuer_seal,
                keys: w.keys,
                clock: &clock,
            };
            proof
                .authenticate(ledger, tx, now)?
                .fingerprint()
                .as_str()
                .to_owned()
        };
        if docs
            .insert(
                fingerprint,
                signoff_document(&w.envelope, &w.host_seal, &w.issuer_seal)?,
            )
            .is_some()
        {
            return Err(invalid());
        }
    }
    Ok(docs)
}

pub(in crate::ledger) fn add_lineage(
    excluded: &mut SignoffExclusions,
    lineage: &Value,
) -> Result<(), StoreError> {
    let realm = text(field(lineage, "binding")?, "realm")?;
    for member in field(lineage, "members")?.as_arr().ok_or_else(invalid)? {
        excluded
            .requesters
            .push(SubjectId::new(realm, text(member, "principal")?));
        excluded
            .agents
            .push(SubjectId::new(realm, text(member, "agent")?));
    }
    Ok(())
}
