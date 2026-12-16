//! Read-only M6 inspection using public verification records pinned by the launcher.
use super::{configured_path, input, regular_file};
use std::{
    collections::BTreeMap,
    env,
    time::{SystemTime, UNIX_EPOCH},
};
use writ_broker::clock::{timestamp_from_parts, ClockError, TrustedClock};
use writ_kernel::{
    json::{self, Digest, Value},
    time::Timestamp,
};
use writ_policy_management_lab::{Error, Result, Scope};
use writ_policy_publication_lab::{
    Approval, CurrentTrust, Error as RegistryError, Intent, Purpose, Registry,
    Scope as PublicationScope, TrustAuthority, VerificationKey, VerificationSource,
};

pub struct InspectionTrust(BTreeMap<String, VerificationKey>);

impl TrustAuthority for InspectionTrust {
    fn current(&self) -> std::result::Result<impl CurrentTrust + '_, RegistryError> {
        Ok(self)
    }
}
impl VerificationSource for &InspectionTrust {
    fn resolve(&self, id: &str) -> std::result::Result<VerificationKey, RegistryError> {
        self.0.get(id).cloned().ok_or(RegistryError::Trust)
    }
}
impl TrustedClock for &InspectionTrust {
    fn now(&self) -> std::result::Result<Timestamp, ClockError> {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| ClockError::Overflow)?;
        timestamp_from_parts(
            now.as_secs().try_into().map_err(|_| ClockError::Overflow)?,
            now.subsec_nanos(),
        )
        .ok_or(ClockError::Overflow)
    }
}
impl CurrentTrust for &InspectionTrust {
    fn approve(
        &self,
        _: &Intent,
        _: &[u8],
        _: Timestamp,
    ) -> std::result::Result<Approval, RegistryError> {
        Err(RegistryError::Authority)
    }
}

fn trust(raw: &[u8], pin: &str, scope: &PublicationScope) -> Result<InspectionTrust> {
    if Digest::of_bytes(raw).as_str() != pin {
        return Err(Error::Unavailable);
    }
    let doc = json::parse(raw).map_err(|_| Error::Unavailable)?;
    if doc.as_obj().map(|m| m.len()) != Some(3)
        || doc.get("version").and_then(Value::as_str) != Some("writ-policy-inspection-trust/1")
        || doc.get("scope") != Some(&scope.to_value())
    {
        return Err(Error::Unavailable);
    }
    let records = doc
        .get("keys")
        .and_then(Value::as_arr)
        .ok_or(Error::Unavailable)?;
    if records.len() > 128 {
        return Err(Error::LimitExceeded);
    }
    let mut keys = BTreeMap::new();
    for record in records {
        let text = |key| {
            record
                .get(key)
                .and_then(Value::as_str)
                .ok_or(Error::Unavailable)
        };
        let time = |key| Timestamp::parse_strict(text(key)?).ok_or(Error::Unavailable);
        if record.as_obj().map(|o| o.len()) != Some(6) {
            return Err(Error::Unavailable);
        }
        let id = text("key_id")?;
        let material = text("public_key_hex")?;
        let mut public_key = [0; 32];
        if material.len() != 64 || !material.bytes().all(|byte| byte.is_ascii_hexdigit()) {
            return Err(Error::Unavailable);
        }
        for (index, byte) in public_key.iter_mut().enumerate() {
            *byte = u8::from_str_radix(&material[index * 2..index * 2 + 2], 16)
                .map_err(|_| Error::Unavailable)?;
        }
        let key = VerificationKey {
            key_id: id.into(),
            scope: scope.clone(),
            public_key,
            purpose: match text("purpose")? {
                "authorization" => Purpose::Authorization,
                "acceptance" => Purpose::Acceptance,
                _ => return Err(Error::Unavailable),
            },
            not_before: time("not_before")?,
            expires_at: time("expires_at")?,
            revoked: record
                .get("revoked")
                .and_then(Value::as_bool)
                .ok_or(Error::Unavailable)?,
        };
        if key.not_before >= key.expires_at || keys.insert(id.into(), key).is_some() {
            return Err(Error::Unavailable);
        }
    }
    Ok(InspectionTrust(keys))
}

pub fn open(scope: &Scope) -> Result<Registry<InspectionTrust>> {
    let scope =
        PublicationScope::new(&scope.tenant, &scope.project).map_err(|_| Error::Unavailable)?;
    let raw = input(
        regular_file(&configured_path("WRIT_POLICY_INSPECTION_TRUST")?)?,
        64 * 1024,
    )?;
    let pin = env::var("WRIT_POLICY_INSPECTION_TRUST_DIGEST").map_err(|_| Error::Unavailable)?;
    let trust = trust(&raw, &pin, &scope)?;
    Registry::open_for_inspection(
        &configured_path("WRIT_POLICY_PUBLICATION_DB")?,
        scope,
        trust,
    )
    .map_err(|_| Error::Unavailable)
}
