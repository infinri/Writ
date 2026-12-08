//! Trusted preparation of the M5b create-only control, before authorization.
//! The host wire format has no root, identity, revision, key or grant fields.
//! Socket dispatch stays behind the M5a and J-2/J-8 deployment gates.

use writ_broker::effects::{canonical_target, valid_root_id};
use writ_broker::runner::SnapshotContent;
use writ_broker::writ_kernel::json::{self, Digest, Value};
use writ_ledger_sqlite::VerifiedSnapshot;
use writ_rpc::effect::CreateWrite;

use crate::seal::{self, ConnectionIdentity, SealRefusal, Sealed};
use crate::Service;

/// The admitted target selected by the trusted host integration. These are
/// installation inputs, separate from the client's create-only document.
pub struct CreateTarget<'a> {
    /// Admitted tenant for this root.
    pub tenant_id: &'a str,
    /// Admitted project within the tenant.
    pub project_id: &'a str,
    /// Registered filesystem effect root identifier.
    pub root_id: &'a str,
    /// Maximum target length in UTF-8 bytes.
    pub max_path_bytes: usize,
    /// Maximum number of target path components.
    pub max_depth: usize,
    /// Maximum source size admitted by this root.
    pub max_file_bytes: u64,
}

/// An internal preparation failure. A receipt can only come from the broker.
#[derive(Debug, PartialEq, Eq)]
pub enum CreateRefusal {
    /// Invalid control shape, path, or configured root.
    InvalidControl,
    /// The target or OS principal differs from the admitted binding.
    ScopeMismatch,
    /// Immutable scoped bytes matching the proposal could not be established.
    SnapshotUnavailable,
    /// Trusted time was unavailable for seal issuance.
    TimeUnavailable,
    /// Issuance or verification of the ingress seal failed.
    Seal(SealRefusal),
}

impl Service {
    /// Resolve the submitted snapshot in the admitted connection's scope and
    /// seal the exact create-only action with the active service key. This is
    /// a trusted composition entry point, with no effect adapter or dispatch.
    pub fn seal_create_only(
        &self,
        connection: &ConnectionIdentity,
        target: &CreateTarget<'_>,
        control: &Value,
    ) -> Result<Sealed, CreateRefusal> {
        let create = CreateWrite::decode(control).ok_or(CreateRefusal::InvalidControl)?;
        let binding = &connection.binding;
        if self.config().binding(binding.uid) != Some(binding)
            || connection.os_principal != writ_rpc::os_principal(binding.uid)
            || target.tenant_id != binding.tenant_id
            || target.project_id != binding.project_id
        {
            return Err(CreateRefusal::ScopeMismatch);
        }
        if !valid_root_id(target.root_id)
            || !canonical_target(
                create.relative_path,
                target.max_path_bytes,
                target.max_depth,
            )
        {
            return Err(CreateRefusal::InvalidControl);
        }
        if !self.snapshots().immutable() {
            return Err(CreateRefusal::SnapshotUnavailable);
        }
        let snapshot = self
            .snapshots()
            .read(&binding.tenant_id, &binding.project_id, create.snapshot_id)
            .ok()
            .flatten()
            .ok_or(CreateRefusal::SnapshotUnavailable)?;
        let proposal = create_proposal(connection, create, target, &snapshot)?;
        if !self.snapshots().immutable() {
            return Err(CreateRefusal::SnapshotUnavailable);
        }
        let now = self.now().ok_or(CreateRefusal::TimeUnavailable)?;
        seal::seal(
            connection,
            &proposal,
            self.keys(),
            self.ledger().as_ref(),
            now,
        )
        .map_err(CreateRefusal::Seal)
    }
}

pub(super) fn create_proposal(
    connection: &ConnectionIdentity,
    create: CreateWrite<'_>,
    target: &CreateTarget<'_>,
    snapshot: &VerifiedSnapshot,
) -> Result<Value, CreateRefusal> {
    let source = snapshot
        .files
        .iter()
        .find(|f| f.path == create.source_path)
        .ok_or(CreateRefusal::SnapshotUnavailable)?;
    if snapshot.manifest_digest != create.manifest_digest
        || source.bytes.len() as u64 > target.max_file_bytes
        || Digest::of_bytes(&source.bytes).as_str() != create.content_digest
    {
        return Err(CreateRefusal::SnapshotUnavailable);
    }
    let resource = format!(
        "file:{}/{}/{}/{}",
        target.tenant_id, target.project_id, target.root_id, create.relative_path
    );
    let mut action = json::obj([
        ("kind", json::s("fs.write")),
        (
            "resource",
            json::obj([
                ("uri", json::s(&resource)),
                ("canonical_resource_id", json::s(&resource)),
            ]),
        ),
        ("requested_capabilities", Value::Arr(Vec::new())),
        (
            "attributes",
            json::obj([
                ("snapshot_id", json::s(create.snapshot_id)),
                ("manifest_digest", json::s(create.manifest_digest)),
                ("content_digest", json::s(create.content_digest)),
                ("source_path", json::s(create.source_path)),
                ("mode", json::s("create_only")),
            ]),
        ),
    ]);
    let digest = json::digest(&action).map_err(|_| CreateRefusal::InvalidControl)?;
    if let Value::Obj(fields) = &mut action {
        fields.insert("action_digest".into(), json::s(digest.as_str()));
    }
    let request_id = seal::scoped_idempotency_key(
        &connection.os_principal,
        target.tenant_id,
        target.project_id,
        create.idempotency_key,
    )
    .ok_or(CreateRefusal::InvalidControl)?;
    Ok(json::obj([
        ("request_id", json::s(&request_id)),
        ("trace_id", json::s(&connection.session_id)),
        ("idempotency_key", json::s(create.idempotency_key)),
        ("action", action),
    ]))
}
