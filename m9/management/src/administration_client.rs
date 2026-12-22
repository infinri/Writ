//! The credential owner authenticates and orders administration inside its own transaction.
use std::{
    env, fs,
    io::{Read, Write},
    net::Shutdown,
    os::unix::fs::{FileTypeExt, MetadataExt},
    path::{Component, Path, PathBuf},
    time::Duration,
};
use writ_kernel::json;
use writ_policy_management_lab::{Error, Result, Scope};

fn trusted_socket(path: &Path, owner: u32) -> Result<()> {
    if !path.is_absolute()
        || !path
            .components()
            .all(|c| matches!(c, Component::RootDir | Component::Normal(_)))
    {
        return Err(Error::Unavailable);
    }
    let mut prefix = PathBuf::new();
    for part in path.components() {
        prefix.push(part.as_os_str());
        let info = fs::symlink_metadata(&prefix).map_err(|_| Error::Unavailable)?;
        if prefix == path {
            if !info.file_type().is_socket() || info.uid() != owner || info.mode() & 0o007 != 0 {
                return Err(Error::Unavailable);
            }
        } else if !info.is_dir()
            || (info.uid() != 0 && info.uid() != owner)
            || (info.mode() & 0o022 != 0 && !(info.uid() == 0 && info.mode() & 0o1000 != 0))
        {
            return Err(Error::Unavailable);
        }
    }
    Ok(())
}

pub fn invoke(
    family: &str,
    catalog: &Path,
    token: &[u8],
    raw: &[u8],
    html: bool,
) -> Result<(Vec<u8>, bool)> {
    let (channel, uid) = match family {
        "integrations" => (
            "WRIT_INTEGRATION_OWNER_SOCKET",
            "WRIT_INTEGRATION_OWNER_UID",
        ),
        "keys" => ("WRIT_KEY_OWNER_SOCKET", "WRIT_KEY_OWNER_UID"),
        "contracts" => ("WRIT_CONTRACT_OWNER_SOCKET", "WRIT_CONTRACT_OWNER_UID"),
        "packs" => ("WRIT_PACK_OWNER_SOCKET", "WRIT_PACK_OWNER_UID"),
        "policy" => ("WRIT_POLICY_OWNER_SOCKET", "WRIT_POLICY_OWNER_UID"),
        "evaluators" => ("WRIT_EVALUATOR_OWNER_SOCKET", "WRIT_EVALUATOR_OWNER_UID"),
        "waivers" => ("WRIT_WAIVER_OWNER_SOCKET", "WRIT_WAIVER_OWNER_UID"),
        "administration" => ("WRIT_ADMIN_OWNER_SOCKET", "WRIT_ADMIN_OWNER_UID"),
        _ => return Err(Error::InvalidRequest),
    };
    let path = PathBuf::from(env::var_os(channel).ok_or(Error::Unavailable)?);
    let owner = env::var(uid)
        .map_err(|_| Error::Unavailable)?
        .parse::<u32>()
        .map_err(|_| Error::Unavailable)?;
    trusted_socket(&path, owner)?;
    let request = json::parse(raw).map_err(|_| Error::InvalidRequest)?;
    let op = request
        .get("operation")
        .and_then(|v| v.as_str())
        .ok_or(Error::InvalidRequest)?;
    let scope = request.get("scope").ok_or(Error::InvalidRequest)?;
    let text = |field| {
        scope
            .get(field)
            .and_then(|v| v.as_str())
            .map(str::to_owned)
            .ok_or(Error::InvalidRequest)
    };
    let scope = Scope {
        tenant: text("tenant")?,
        project: text("project")?,
    };
    // Authenticate the live peer before disclosing a credential, including on BSD/macOS.
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_io()
        .build()
        .map_err(|_| Error::Unavailable)?;
    let connection = runtime
        .block_on(tokio::net::UnixStream::connect(&path))
        .map_err(|_| Error::Unavailable)?;
    if connection
        .peer_cred()
        .map_err(|_| Error::Unavailable)?
        .uid()
        != owner
    {
        return Err(Error::Unauthorized);
    }
    let mut stream = connection.into_std().map_err(|_| Error::Unavailable)?;
    stream
        .set_nonblocking(false)
        .map_err(|_| Error::Unavailable)?;
    let timeout = Some(Duration::from_secs(4));
    stream
        .set_read_timeout(timeout)
        .map_err(|_| Error::Unavailable)?;
    stream
        .set_write_timeout(timeout)
        .map_err(|_| Error::Unavailable)?;
    let catalog_id = fs::symlink_metadata(catalog).map_err(|_| Error::Unavailable)?;
    if !catalog_id.is_file() {
        return Err(Error::Unavailable);
    }
    for value in [catalog_id.dev(), catalog_id.ino()] {
        stream
            .write_all(&value.to_be_bytes())
            .map_err(|_| Error::Unavailable)?;
    }
    for bytes in [token, raw] {
        let size = u32::try_from(bytes.len()).map_err(|_| Error::LimitExceeded)?;
        stream
            .write_all(&size.to_be_bytes())
            .and_then(|_| stream.write_all(bytes))
            .map_err(|_| Error::Unavailable)?;
    }
    stream
        .shutdown(Shutdown::Write)
        .map_err(|_| Error::Unavailable)?;
    let mut report = Vec::new();
    stream
        .take(65537)
        .read_to_end(&mut report)
        .map_err(|_| Error::Unavailable)?;
    if report.len() > 65536 {
        return Err(Error::LimitExceeded);
    }
    let result = json::parse(&report).map_err(|_| Error::Unavailable)?;
    let ok = result
        .get("ok")
        .and_then(|v| v.as_bool())
        .ok_or(Error::Unavailable)?;
    if !html {
        return Ok((report, ok));
    }
    if !ok {
        return Err(Error::Unauthorized);
    }
    let data = result.get("result").ok_or(Error::Unavailable)?;
    let rendered = crate::views::local_administration(&scope, op, data)?;
    Ok((rendered.into_bytes(), true))
}
