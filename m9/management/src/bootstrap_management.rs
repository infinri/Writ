//! Offline, one-time first administration grant at the existing private credential owner.
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use std::{fs, os::unix::fs::MetadataExt, path::Path, time::Duration};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::{Error, Result};

fn label<'a>(value: &'a Value, name: &str) -> Result<&'a str> {
    value
        .get(name)
        .and_then(Value::as_str)
        .filter(|s| {
            !s.is_empty()
                && s.len() <= 64
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
        })
        .ok_or(Error::InvalidRequest)
}

fn private_catalog(path: &Path) -> Result<(u64, u64)> {
    let owner = rustix::process::geteuid().as_raw();
    let dir = path.parent().ok_or(Error::InvalidRequest)?;
    if !path.is_absolute() || fs::canonicalize(path).map_err(|_| Error::Unauthorized)? != path {
        return Err(Error::Unauthorized);
    }
    let parent = fs::symlink_metadata(dir).map_err(|_| Error::Unauthorized)?;
    let file = fs::symlink_metadata(path).map_err(|_| Error::Unauthorized)?;
    if !parent.is_dir()
        || parent.uid() != owner
        || parent.mode() & 0o077 != 0
        || !file.is_file()
        || file.uid() != owner
        || file.mode() & 0o022 != 0
        || file.nlink() != 1
    {
        return Err(Error::Unauthorized);
    }
    Ok((file.dev(), file.ino()))
}

pub(super) fn run(path: &Path, credential: &[u8], raw: &[u8], apply: bool) -> Result<Vec<u8>> {
    if !(32..=writ_policy_management_lab::MAX_CREDENTIAL).contains(&credential.len()) {
        return Err(Error::Unauthorized);
    }
    let request = json::parse(raw).map_err(|_| Error::InvalidRequest)?;
    let fields = request.as_obj().ok_or(Error::InvalidRequest)?;
    if fields.len() != 3 + usize::from(apply) {
        return Err(Error::InvalidRequest);
    }
    let installation = label(&request, "installation")?;
    let generation = label(&request, "generation")?;
    let scope = request
        .get("scope")
        .filter(|v| v.as_obj().is_some_and(|s| s.len() == 2))
        .ok_or(Error::InvalidRequest)?;
    let tenant = label(scope, "tenant")?;
    let project = label(scope, "project")?;
    let file_identity = private_catalog(path)?;
    let flags = if apply {
        OpenFlags::SQLITE_OPEN_READ_WRITE
    } else {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    };
    let mut db = Connection::open_with_flags(path, flags | OpenFlags::SQLITE_OPEN_NOFOLLOW)
        .map_err(|_| Error::Unavailable)?;
    db.busy_timeout(Duration::from_secs(1))
        .map_err(|_| Error::Unavailable)?;
    db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA foreign_keys=ON")
        .map_err(|_| Error::Unavailable)?;
    let tx = db
        .transaction_with_behavior(if apply {
            TransactionBehavior::Immediate
        } else {
            TransactionBehavior::Deferred
        })
        .map_err(|_| Error::Unavailable)?;
    if private_catalog(path)? != file_identity {
        return Err(Error::Unauthorized);
    }
    let bound:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM local_admin_installation i,pragma_application_id,pragma_user_version,pragma_journal_mode
        WHERE i.single=1 AND i.installation=? AND i.generation=? AND i.tenant=? AND application_id=1464421681 AND user_version=1 AND journal_mode IN ('delete','truncate','persist'))",
        params![installation,generation,tenant],|r|r.get(0)).map_err(|_|Error::Unavailable)?;
    if !bound {
        return Err(Error::Unavailable);
    }
    let fingerprint = Digest::of_bytes(credential);
    let subject = || -> Result<String> {
        tx.query_row("SELECT p.subject FROM credentials c JOIN principals p USING(subject)
       JOIN local_tenant_accounts t ON t.subject=p.subject AND t.tenant=?2 JOIN local_projects j ON j.tenant=t.tenant AND j.project=?3
       WHERE c.fingerprint=?1 AND c.issued<=unixepoch() AND c.expires>unixepoch() AND c.revoked=0 AND p.active=1 AND p.realm='management' AND j.archived=0
       AND NOT EXISTS(SELECT 1 FROM local_project_accounts a WHERE a.tenant=t.tenant AND a.project=j.project AND a.subject=p.subject AND a.active=0)
       AND (EXISTS(SELECT 1 FROM local_project_accounts a WHERE a.tenant=t.tenant AND a.project=j.project AND a.subject=p.subject AND a.active=1)
            OR EXISTS(SELECT 1 FROM scoped_grants WHERE tenant=t.tenant AND project=j.project AND subject=p.subject)
            OR EXISTS(SELECT 1 FROM knowledge_curators WHERE tenant=t.tenant AND project=j.project AND subject=p.subject)
            OR EXISTS(SELECT 1 FROM memory_stewards WHERE tenant=t.tenant AND project=j.project AND subject=p.subject)
            OR EXISTS(SELECT 1 FROM knowledge_operators WHERE tenant=t.tenant AND project=j.project AND subject=p.subject))",
        params![fingerprint.as_str(),tenant,project],|r|r.get(0)).optional().map_err(|_|Error::Unavailable)?.ok_or(Error::Unauthorized)
    };
    let actor = subject()?;
    let plan = json::obj([
        ("contract", json::s("writ-first-management-admin/1")),
        ("installation", json::s(installation)),
        ("generation", json::s(generation)),
        ("scope", scope.clone()),
        ("subject", json::s(&actor)),
    ]);
    let confirmation = json::digest(&plan).map_err(|_| Error::Unavailable)?;
    if apply && request.get("confirmation").and_then(Value::as_str) != Some(confirmation.as_str()) {
        return Err(Error::InvalidRequest);
    }
    // Audit survives revocation. There is no second bootstrap after that grant is removed.
    let history:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM installation_grant_sources WHERE installation=?) OR EXISTS(SELECT 1 FROM installation_admins WHERE installation=?)",params![installation,installation],|r|r.get(0)).map_err(|_|Error::Unavailable)?;
    let previous:Option<i64>=if tx.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='first_management_admin')",[],|r|r.get::<_,bool>(0)).map_err(|_|Error::Unavailable)?{
        tx.query_row("SELECT a.seq FROM first_management_admin b JOIN installation_grant_sources s USING(seq)
            JOIN credential_audit a USING(seq) JOIN installation_admins g ON g.installation=s.installation AND g.tenant=a.tenant AND g.project=a.project AND g.subject=a.subject
            WHERE b.confirmation=? AND s.installation=? AND a.tenant=? AND a.project=? AND a.subject=? AND a.role='installation-admin' AND a.change='grant.added'",
            params![confirmation.as_str(),installation,tenant,project,actor],|r|r.get(0)).optional().map_err(|_|Error::Unavailable)?
    }else{None};
    if history && previous.is_none() {
        return Err(Error::RevisionConflict);
    }
    let mut receipt = previous;
    if apply && receipt.is_none() {
        tx.execute_batch("CREATE TABLE IF NOT EXISTS first_management_admin(seq INTEGER PRIMARY KEY REFERENCES installation_grant_sources(seq), confirmation TEXT NOT NULL UNIQUE) STRICT;
            CREATE TRIGGER IF NOT EXISTS first_admin_no_update BEFORE UPDATE ON first_management_admin BEGIN SELECT RAISE(ABORT,'retain commissioning receipt'); END;
            CREATE TRIGGER IF NOT EXISTS first_admin_no_delete BEFORE DELETE ON first_management_admin BEGIN SELECT RAISE(ABORT,'retain commissioning receipt'); END;
            CREATE TRIGGER IF NOT EXISTS first_admin_no_replace BEFORE INSERT ON first_management_admin WHEN EXISTS(SELECT 1 FROM first_management_admin) BEGIN SELECT RAISE(ABORT,'first administrator already recorded'); END").map_err(|_|Error::Unavailable)?;
        tx.execute(
            "INSERT INTO installation_admins(installation,tenant,project,subject) VALUES(?,?,?,?)",
            params![installation, tenant, project, actor],
        )
        .map_err(|_| Error::Unavailable)?;
        let seq: i64 = tx
            .query_row(
                "SELECT seq FROM installation_grant_sources WHERE installation=?",
                [installation],
                |r| r.get(0),
            )
            .map_err(|_| Error::Unavailable)?;
        tx.execute(
            "INSERT INTO first_management_admin VALUES(?,?)",
            params![seq, confirmation.as_str()],
        )
        .map_err(|_| Error::Unavailable)?;
        receipt = Some(seq);
    }
    if subject()? != actor || private_catalog(path)? != file_identity {
        return Err(Error::Unauthorized);
    }
    tx.commit().map_err(|_| Error::Unavailable)?;
    Ok(json::obj([
        ("ok", Value::Bool(true)),
        (
            "result",
            json::obj([
                ("preview", Value::Bool(!apply)),
                ("plan", plan),
                ("confirmation", json::s(confirmation.as_str())),
                (
                    "grant_audit_sequence",
                    receipt.map_or(Value::Null, Value::Int),
                ),
            ]),
        ),
    ])
    .to_json_text()
    .into_bytes())
}
