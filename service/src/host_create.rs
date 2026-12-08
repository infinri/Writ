//! Trusted preparation and broker routing for the M5b create-only control.
//! The host wire format has no root, identity, revision, key or grant fields.
//! Socket dispatch stays behind the M5a and J-2/J-8 deployment gates.

use writ_broker::effects::{canonical_target, valid_root_id};
use writ_broker::execute::Executed;
use writ_broker::grants::Replay;
use writ_broker::runner::SnapshotContent;
use writ_broker::writ_kernel::json::{self, Digest, Value};
use writ_ledger_sqlite::VerifiedSnapshot;
use writ_rpc::effect::CreateWrite;

use crate::launcher_runner::{LauncherBroker, LauncherBrokerConfig};
use crate::seal::{self, ConnectionIdentity, SealRefusal, Sealed};
use crate::{generic, refused, Running, Service, StartError, SERVICE_STOPPING};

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

impl Running {
    /// Serve create-only controls inside the reconciled service broker. The
    /// trusted integration supplies its registered root and passes identities
    /// from J-2 admission. No host frame can choose the route, key or grant.
    /// The installed runner-only listener does not register this handler.
    pub fn with_create_only_dispatch<R>(
        &self,
        inputs: LauncherBrokerConfig<'_>,
        target: &CreateTarget<'_>,
        serve: impl FnOnce(&dyn Fn(&ConnectionIdentity, &Value) -> Value) -> R,
    ) -> Result<R, StartError> {
        if !valid_root_id(target.root_id)
            || inputs
                .fs_roots
                .iter()
                .filter(|(id, _)| *id == target.root_id)
                .count()
                != 1
        {
            return Err(StartError::CreateTarget);
        }
        self.with_launcher_broker(inputs, |broker| {
            serve(&|connection, control| {
                let Some(_in_flight) = self.lifecycle().enter() else {
                    return refused(SERVICE_STOPPING);
                };
                if !self.launcher_broker_reconciled() {
                    return generic();
                }
                let sealed = match self.service().seal_create_only(connection, target, control) {
                    Ok(sealed) => sealed,
                    Err(CreateRefusal::TimeUnavailable) => return refused("TIME_UNAVAILABLE"),
                    Err(CreateRefusal::Seal(error)) => return refused(error.external_code()),
                    Err(_) => return generic(),
                };
                if !self.launcher_broker_reconciled() {
                    return generic();
                }
                dispatch_sealed(broker, &sealed)
            })
        })
    }
}

pub(super) fn dispatch_sealed(broker: &LauncherBroker<'_>, sealed: &Sealed) -> Value {
    // The receipt key is derived by the service from the authenticated peer,
    // project and client key. The reply carries its 64-digit opaque ID only
    // after the broker committed (or replayed) an observed outcome.
    let Some(id) = sealed
        .verified
        .request()
        .get("idempotency_key")
        .and_then(Value::as_str)
        .filter(|key| writ_broker::writ_kernel::ids::is_digest(key))
        .and_then(|key| key.strip_prefix("sha256:"))
    else {
        return generic();
    };
    match broker.execute_from_ledger(&sealed.verified, None).result {
        Ok(
            Executed::EffectCompleted
            | Executed::EffectFailed
            | Executed::Replayed(Replay::EffectCompleted | Replay::EffectFailed),
        ) => json::obj([("ok", Value::Bool(true)), ("receipt_id", json::s(id))]),
        Err(error) => refused(error.external_code()),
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
