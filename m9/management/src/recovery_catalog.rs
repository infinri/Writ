//! Offline integrity check for a private recovery stage. No authority is activated.
use evidence_catalog::{DurableCatalog, Scope};
use std::{
    fs,
    io::{self, Read},
    os::unix::fs::MetadataExt,
    path::Path,
};
use writ_policy_management_lab::{Error, Result};

pub(super) fn verify(directory: &Path) -> Result<()> {
    let uid = rustix::process::geteuid().as_raw();
    for (path, dir) in [
        (directory.to_owned(), true),
        (directory.join("catalog.checkpoint"), false),
        (directory.join("publication_registry"), false),
    ] {
        let m = fs::symlink_metadata(path).map_err(|_| Error::Unavailable)?;
        if m.uid() != uid
            || m.mode() & 0o077 != 0
            || (dir && !m.is_dir())
            || (!dir && (!m.is_file() || m.nlink() != 1))
        {
            return Err(Error::Unavailable);
        }
    }
    let mut raw = Vec::new();
    io::stdin()
        .take(2049)
        .read_to_end(&mut raw)
        .map_err(|_| Error::Unavailable)?;
    if raw.len() > 2048 {
        return Err(Error::InvalidRequest);
    }
    let fields: serde_json::Value =
        serde_json::from_slice(&raw).map_err(|_| Error::InvalidRequest)?;
    let text = |key: &str| {
        fields
            .get(key)
            .and_then(|v| v.as_str())
            .ok_or(Error::InvalidRequest)
    };
    let number = |key: &str| {
        fields
            .get(key)
            .and_then(|v| v.as_u64())
            .ok_or(Error::InvalidRequest)
    };
    let scope = Scope {
        tenant: text("tenant")?,
        project: text("project")?,
    };
    writ_policy_management_lab::audit::verify_staged_registry(
        &directory.join("publication_registry"),
        scope.tenant,
        scope.project,
    )
    .map_err(|_| Error::Unavailable)?;
    let mut remaining = 64 * 1024 * 1024;
    let snapshot = DurableCatalog::snapshot_with_budget(directory, &mut remaining)
        .map_err(|_| Error::Unavailable)?;
    if snapshot.revision() != number("checkpoint_revision")?
        || snapshot.checkpoint_digest().as_str() != text("checkpoint_digest")?
        || snapshot
            .catalog()
            .active_revision(scope)
            .map_err(|_| Error::Unavailable)?
            != Some(number("generation")?)
    {
        return Err(Error::Unavailable);
    }
    Ok(())
}
