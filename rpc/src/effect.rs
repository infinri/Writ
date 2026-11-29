//! Client-side wire contract for a create-only effect and its single framed reply.

use writ_kernel::ids;
use writ_kernel::json::{self, Value};

use crate::frame::{encode, FrameType};

/// A create-only write from immutable snapshot content. The authenticated
/// service must independently establish caller authority and validate all data.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CreateWrite<'a> {
    /// Destination relative to the governed root.
    pub relative_path: &'a str,
    /// Source relative to the referenced snapshot.
    pub source_path: &'a str,
    /// Service-issued snapshot identity.
    pub snapshot_id: &'a str,
    /// Canonical snapshot manifest digest.
    pub manifest_digest: &'a str,
    /// Digest of the source bytes.
    pub content_digest: &'a str,
    /// Client idempotency key, scoped by the authenticated service.
    pub idempotency_key: &'a str,
}

impl<'a> CreateWrite<'a> {
    /// Decode the exact create-only control document after strict JSON framing.
    /// Connection identity, configured limits, snapshot provenance and effect
    /// authorization remain the service's responsibility.
    pub fn decode(value: &'a Value) -> Option<Self> {
        let fields = value.as_obj()?;
        let text = |key: &str| fields.get(key).and_then(Value::as_str);
        if fields.len() != 9
            || text("op")? != "effect.request"
            || text("action")? != "fs.write"
            || text("mode")? != "create_only"
        {
            return None;
        }
        let request = Self {
            relative_path: text("relative_path")?,
            source_path: text("source_path")?,
            snapshot_id: text("snapshot_id")?,
            manifest_digest: text("manifest_digest")?,
            content_digest: text("content_digest")?,
            idempotency_key: text("idempotency_key")?,
        };
        request.valid().then_some(request)
    }

    /// Encode the existing create-only control shape. The local lexical checks
    /// reject malformed requests before they reach the transport.
    pub fn frame(&self) -> Option<Vec<u8>> {
        if !self.valid() {
            return None;
        }
        let document = json::obj([
            ("op", json::s("effect.request")),
            ("action", json::s("fs.write")),
            ("mode", json::s("create_only")),
            ("relative_path", json::s(self.relative_path)),
            ("source_path", json::s(self.source_path)),
            ("snapshot_id", json::s(self.snapshot_id)),
            ("manifest_digest", json::s(self.manifest_digest)),
            ("content_digest", json::s(self.content_digest)),
            ("idempotency_key", json::s(self.idempotency_key)),
        ]);
        let canonical = json::canonical(&document).ok()?;
        encode(FrameType::Control, canonical.as_bytes())
    }

    fn valid(&self) -> bool {
        let key = self.idempotency_key;
        relative_path(self.relative_path)
            && relative_path(self.source_path)
            && self
                .source_path
                .bytes()
                .all(|byte| (0x20..=0x7e).contains(&byte))
            && self
                .snapshot_id
                .strip_prefix("snap-")
                .is_some_and(lower_hex_64)
            && ids::is_digest(self.manifest_digest)
            && ids::is_digest(self.content_digest)
            && !key.is_empty()
            && key.len() <= 200
            && key.bytes().all(|byte| byte.is_ascii_graphic())
    }
}

fn lower_hex_64(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn relative_path(path: &str) -> bool {
    path.len() <= 4096
        && !path.contains('\\')
        && !path.chars().any(char::is_control)
        && path.split('/').count() <= 64
        && path
            .split('/')
            .all(|component| !matches!(component, "" | "." | "..") && component.len() <= 255)
}

/// The two response shapes understood by the effect clients. An error code
/// alone does not establish that a submitted operation had no effect.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum EffectReply {
    /// A receipt identifier returned by the server. Scoped status lookups use
    /// the original client idempotency key.
    Receipt(String),
    /// The bounded external protocol code reported by the peer.
    Error(String),
}

impl EffectReply {
    /// Decode a strict reply object from a peer verified by the transport.
    /// Unknown fields and mixed receipt/error forms are rejected.
    pub fn decode(value: &Value) -> Option<Self> {
        let fields = value.as_obj()?;
        if fields.len() != 2 {
            return None;
        }
        match fields.get("ok") {
            Some(Value::Bool(true)) => fields
                .get("receipt_id")
                .and_then(Value::as_str)
                .filter(|id| ids::is_id(id))
                .map(|id| Self::Receipt(id.into())),
            Some(Value::Bool(false)) => fields
                .get("error")
                .and_then(Value::as_str)
                .filter(|code| code.len() <= 64 && ids::is_reason_code(code))
                .map(|code| Self::Error(code.into())),
            _ => None,
        }
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;
    use writ_kernel::json;

    #[test]
    fn decodes_each_closed_reply_shape() {
        for (wire, expected) in [
            (
                r#"{"ok":true,"receipt_id":"receipt-1"}"#,
                EffectReply::Receipt("receipt-1".into()),
            ),
            (
                r#"{"ok":false,"error":"REQUEST_REFUSED"}"#,
                EffectReply::Error("REQUEST_REFUSED".into()),
            ),
        ] {
            let value = json::parse(wire.as_bytes()).unwrap();
            assert_eq!(EffectReply::decode(&value), Some(expected));
        }
    }

    #[test]
    fn refuses_unknown_fields_id_formats_and_wrong_types() {
        for wire in [
            r#"{"ok":true,"receipt_id":"receipt-1","error":"REQUEST_REFUSED"}"#,
            r#"{"ok":false,"receipt_id":"receipt-1"}"#,
            r#"{"ok":false,"error":"REQUEST_REFUSED","detail":"internal"}"#,
            r#"{"ok":false,"error":"untrusted detail"}"#,
            r#"{"ok":true,"receipt_id":"with spaces"}"#,
            r#"{"ok":true,"receipt_id":9}"#,
            r#"{"ok":"true","receipt_id":"receipt-1"}"#,
            r#"{"ok":true}"#,
            r#"[]"#,
        ] {
            let value = json::parse(wire.as_bytes()).unwrap();
            assert_eq!(EffectReply::decode(&value), None, "{wire}");
        }
        let code = json::obj([
            ("ok", Value::Bool(false)),
            ("error", json::s(&"A".repeat(65))),
        ]);
        assert_eq!(EffectReply::decode(&code), None);
    }
}
