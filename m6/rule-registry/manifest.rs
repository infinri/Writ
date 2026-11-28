//! Offline PolicyManifest 2.0 decoding using the kernel's strict JSON parser.

use writ_kernel::{
    json::{self, JsonError, Value},
    time::Timestamp,
};

use crate::{present, valid_policy_id, Class, FailurePosture, Manifest, Origin};

const REQUIRED: [&str; 11] = [
    "manifest_version",
    "policy_id",
    "version",
    "owner",
    "tenant_scope",
    "enforcement_class",
    "action_kinds",
    "priority",
    "failure_posture",
    "evaluator_binding",
    "test_vectors",
];

const OPTIONAL: [&str; 4] = [
    "bundle_digest",
    "publisher_signature",
    "expires_at",
    "description",
];

#[derive(Debug, PartialEq, Eq)]
pub enum ManifestError {
    Json(JsonError),
    ObjectRequired,
    UnknownField(String),
    InvalidField(&'static str),
    Expired,
}

pub struct ManifestDocument {
    value: Value,
    class: Class,
    failure: FailurePosture,
    expires_at: Option<Timestamp>,
}

impl ManifestDocument {
    pub fn parse(bytes: &[u8]) -> Result<Self, ManifestError> {
        let value = json::parse(bytes).map_err(ManifestError::Json)?;
        let members = value.as_obj().ok_or(ManifestError::ObjectRequired)?;
        if let Some(field) = members.keys().find(|field| {
            !REQUIRED.contains(&field.as_str()) && !OPTIONAL.contains(&field.as_str())
        }) {
            return Err(ManifestError::UnknownField(field.clone()));
        }
        let invalid = ManifestError::InvalidField;
        let required_text = |field| {
            value
                .get(field)
                .and_then(Value::as_str)
                .filter(|value| present(value))
                .ok_or_else(|| invalid(field))
        };
        if required_text("manifest_version")? != "2.0" {
            return Err(invalid("manifest_version"));
        }
        if !valid_policy_id(required_text("policy_id")?) {
            return Err(invalid("policy_id"));
        }
        for field in ["version", "owner", "tenant_scope", "evaluator_binding"] {
            required_text(field)?;
        }
        let class = match required_text("enforcement_class")? {
            "authorization" => Class::Authorization,
            "validation" => Class::Validation,
            "advisory" => Class::Advisory,
            _ => return Err(invalid("enforcement_class")),
        };
        let failure = match required_text("failure_posture")? {
            "deny" => FailurePosture::Deny,
            "unavailable" => FailurePosture::Unavailable,
            "abstain_advisory" => FailurePosture::AbstainAdvisory,
            _ => return Err(invalid("failure_posture")),
        };
        value
            .get("priority")
            .and_then(Value::as_int)
            .ok_or_else(|| invalid("priority"))?;
        for field in ["action_kinds", "test_vectors"] {
            let items = value
                .get(field)
                .and_then(Value::as_arr)
                .ok_or_else(|| invalid(field))?;
            let mut seen = std::collections::BTreeSet::new();
            if items.is_empty()
                || items.iter().any(|value| {
                    !value
                        .as_str()
                        .is_some_and(|text| present(text) && seen.insert(text))
                })
            {
                return Err(invalid(field));
            }
        }

        let optional_text = |field| match value.get(field) {
            None | Some(Value::Null) => Ok(None),
            Some(Value::Str(text)) => Ok(Some(text.as_str())),
            _ => Err(invalid(field)),
        };
        for field in ["bundle_digest", "publisher_signature", "description"] {
            optional_text(field)?;
        }
        let expires_at = optional_text("expires_at")?
            .map(|value| Timestamp::parse_rfc3339(value).ok_or_else(|| invalid("expires_at")))
            .transpose()?;

        Ok(Self {
            value,
            class,
            failure,
            expires_at,
        })
    }

    /// Original validated metadata remains available for inspection. Signatures
    /// and bundle digests are opaque and unverified in this offline document.
    pub fn value(&self) -> &Value {
        &self.value
    }

    fn list(&self, field: &str) -> Vec<&str> {
        self.value
            .get(field)
            .and_then(Value::as_arr)
            .expect("validated manifest array")
            .iter()
            .map(|value| value.as_str().expect("validated manifest array entry"))
            .collect()
    }

    fn view<'a>(
        &'a self,
        origin: Origin<'a>,
        actions: &'a [&'a str],
        vectors: &'a [&'a str],
    ) -> Manifest<'a> {
        let text = |field| {
            self.value
                .get(field)
                .and_then(Value::as_str)
                .expect("validated manifest text")
        };
        Manifest {
            id: text("policy_id"),
            version: text("version"),
            owner: text("owner"),
            tenant: text("tenant_scope"),
            class: self.class,
            action_kinds: actions,
            priority: self
                .value
                .get("priority")
                .and_then(Value::as_int)
                .expect("validated manifest priority"),
            failure: self.failure,
            evaluator: text("evaluator_binding"),
            test_vectors: vectors,
            origin,
        }
    }
}

/// Borrow a batch of documents for compilation. The fixture caller supplies
/// each review origin independently of the document. An expired document
/// rejects the batch before the compiler sees any manifest.
pub fn with_manifests<T>(
    documents: &[(&ManifestDocument, Origin<'_>)],
    now: Timestamp,
    use_manifests: impl FnOnce(&[Manifest<'_>]) -> T,
) -> Result<T, ManifestError> {
    if documents
        .iter()
        .any(|(doc, _)| doc.expires_at.is_some_and(|expiry| now >= expiry))
    {
        return Err(ManifestError::Expired);
    }
    let lists: Vec<_> = documents
        .iter()
        .map(|(doc, _)| (doc.list("action_kinds"), doc.list("test_vectors")))
        .collect();
    let manifests: Vec<_> = documents
        .iter()
        .zip(&lists)
        .map(|((doc, origin), (actions, vectors))| doc.view(*origin, actions, vectors))
        .collect();
    Ok(use_manifests(&manifests))
}
