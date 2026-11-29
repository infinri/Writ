use std::ffi::OsStr;

use writ_kernel::{ids, json};
use writ_rpc::frame::MAX_CONTROL_BYTES;

use crate::{
    parse_control, snapshot_id_has_storage_shape, snapshot_source_has_storage_shape, text,
    CreateProposal, InputError, Phase, WriteObservation, MAX_COMPONENT_BYTES, MAX_TARGET_BYTES,
    MAX_TARGET_DEPTH,
};

/// Project an advisory observation from the generic CLI's synthetic JSON shape.
pub fn cli_observation(bytes: &[u8]) -> Result<WriteObservation, InputError> {
    let fields = parse_control(bytes)?;
    let phase = match (text(&fields, "phase")?, text(&fields, "operation")?) {
        ("before", "file-write") => Phase::BeforeTool,
        ("prompt", "file-write") => Phase::PermissionPrompt,
        _ => return Err(InputError::UnknownOperation),
    };
    let path = text(&fields, "target")?;
    if !is_relative(path) {
        return Err(InputError::Malformed);
    }
    Ok(WriteObservation {
        phase,
        relative_path: path.to_owned(),
    })
}

/// Translate the generic CLI's synthetic, create-only protected request.
pub fn cli_protected_write(bytes: &[u8]) -> Result<CreateProposal, InputError> {
    let fields = parse_control(bytes)?;
    if fields.len() != 6 {
        return Err(InputError::Malformed);
    }
    if text(&fields, "command")? != "create-file" {
        return Err(InputError::UnknownOperation);
    }

    create_proposal(
        text(&fields, "target")?,
        text(&fields, "source")?,
        text(&fields, "snapshot")?,
        text(&fields, "manifest")?,
        text(&fields, "content")?,
    )
}

/// Local command and its caller-supplied correlation key. The service
/// scopes this key to the admitted principal and project before use.
#[derive(Debug, PartialEq, Eq)]
pub struct CreateCommand {
    proposal: CreateProposal,
    idempotency_key: String,
}

impl CreateCommand {
    pub fn proposal(&self) -> &CreateProposal {
        &self.proposal
    }

    /// Prepare the existing development MCP wire shape for conventional
    /// recording-peer tests. The service determines all authority.
    pub fn effect_request(&self) -> json::Value {
        let proposal = &self.proposal;
        json::obj([
            ("op", json::s("effect.request")),
            ("action", json::s("fs.write")),
            ("mode", json::s("create_only")),
            ("relative_path", json::s(&proposal.relative_path)),
            ("source_path", json::s(&proposal.source_path)),
            ("snapshot_id", json::s(&proposal.snapshot_id)),
            ("manifest_digest", json::s(&proposal.manifest_digest)),
            ("content_digest", json::s(&proposal.content_digest)),
            ("idempotency_key", json::s(&self.idempotency_key)),
        ])
    }
}

/// Parse a fixed command shape into an inert proposal. The input starts
/// with the subcommand and excludes argv[0]. No shell or filesystem is used.
pub fn cli_create_command(args: &[&OsStr]) -> Result<CreateCommand, InputError> {
    let [command, rest @ ..] = args else {
        return Err(InputError::Malformed);
    };
    let command = command.to_str().ok_or(InputError::Malformed)?;
    if command != "create-file" {
        return Err(InputError::UnknownOperation);
    }
    if rest.len() != 12 {
        return Err(InputError::Malformed);
    }

    let mut bytes = command.len();
    let mut target = None;
    let mut source = None;
    let mut snapshot = None;
    let mut manifest = None;
    let mut content = None;
    let mut key = None;
    for pair in rest.chunks_exact(2) {
        let flag = pair[0].to_str().ok_or(InputError::Malformed)?;
        let value = pair[1].to_str().ok_or(InputError::Malformed)?;
        bytes = bytes.saturating_add(flag.len()).saturating_add(value.len());
        if bytes > MAX_CONTROL_BYTES as usize {
            return Err(InputError::Oversized);
        }
        let field = match flag {
            "--target" => &mut target,
            "--source" => &mut source,
            "--snapshot" => &mut snapshot,
            "--manifest" => &mut manifest,
            "--content" => &mut content,
            "--idempotency-key" => &mut key,
            _ => return Err(InputError::Malformed),
        };
        if field.replace(value).is_some() {
            return Err(InputError::Malformed);
        }
    }
    let source = source.ok_or(InputError::Malformed)?;
    let key = key.ok_or(InputError::Malformed)?;
    if !is_relative(source)
        || key.is_empty()
        || key.len() > 200
        || !key.bytes().all(|byte| byte.is_ascii_graphic())
    {
        return Err(InputError::Malformed);
    }
    let proposal = create_proposal(
        target.ok_or(InputError::Malformed)?,
        source,
        snapshot.ok_or(InputError::Malformed)?,
        manifest.ok_or(InputError::Malformed)?,
        content.ok_or(InputError::Malformed)?,
    )?;
    Ok(CreateCommand {
        proposal,
        idempotency_key: key.to_owned(),
    })
}

fn create_proposal(
    target: &str,
    source: &str,
    snapshot: &str,
    manifest: &str,
    content: &str,
) -> Result<CreateProposal, InputError> {
    if !(is_relative(target)
        && snapshot_source_has_storage_shape(source)
        && snapshot_id_has_storage_shape(snapshot)
        && ids::is_digest(manifest)
        && ids::is_digest(content))
    {
        return Err(InputError::Malformed);
    }

    Ok(CreateProposal {
        relative_path: target.to_owned(),
        source_path: source.to_owned(),
        snapshot_id: snapshot.to_owned(),
        manifest_digest: manifest.to_owned(),
        content_digest: content.to_owned(),
    })
}

fn is_relative(path: &str) -> bool {
    path.len() <= MAX_TARGET_BYTES
        && !path.contains('\\')
        && path.split('/').count() <= MAX_TARGET_DEPTH
        && !path.chars().any(char::is_control)
        && path.split('/').all(|component| {
            !component.is_empty()
                && component != "."
                && component != ".."
                && component.len() <= MAX_COMPONENT_BYTES
        })
}
