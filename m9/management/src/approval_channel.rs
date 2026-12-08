//! Locate the public login page of a separately admitted M4 approval service.
use rusqlite::params;
use std::{fs::File, io::Read, path::PathBuf};
use writ_kernel::{
    ids,
    json::{self, Digest, Value},
};
use writ_policy_management_lab::{ApprovalChannelBoundary, Error, PinnedPrincipal, Result, Scope};

pub struct LocalApproval {
    pub observer: crate::operations::Observer,
    pub config: PathBuf,
    pub digest: String,
}

impl ApprovalChannelBoundary for LocalApproval {
    fn landing(&self, scope: &Scope, guard: &dyn PinnedPrincipal) -> Result<Value> {
        let now = crate::source_lifecycle::local_time(guard)?;
        let db = self.observer.open()?;
        let (proof,until):(String,i64) = db.query_row("SELECT admission_digest,valid_until FROM admitted_approval_channels
            WHERE tenant=?1 AND project=?2 AND config_digest=?3 AND observed_at<=?4 AND ?4<valid_until",
            params![scope.tenant,scope.project,self.digest,now],|row| Ok((row.get(0)?,row.get(1)?)))
            .map_err(|_|Error::Unavailable)?;
        if !ids::is_digest(&proof) || !self.config.is_absolute() {
            return Err(Error::Unavailable);
        }
        use rustix::fs::{open, Mode, OFlags};
        let file = File::from(
            open(
                &self.config,
                OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK,
                Mode::empty(),
            )
            .map_err(|_| Error::Unavailable)?,
        );
        if !file.metadata().map_err(|_| Error::Unavailable)?.is_file() {
            return Err(Error::Unavailable);
        }
        let mut bytes = Vec::new();
        file.take(1_048_577)
            .read_to_end(&mut bytes)
            .map_err(|_| Error::Unavailable)?;
        if bytes.len() > 1_048_576 || Digest::of_bytes(&bytes).as_str() != self.digest {
            return Err(Error::Unavailable);
        }
        let cfg = json::parse(&bytes).map_err(|_| Error::Unavailable)?;
        let text = |v: Option<&Value>| v.and_then(Value::as_str).map(str::to_owned);
        if text(cfg.get("contract")).as_deref() != Some("writ-service-config/1")
            || text(cfg.get("sockets").and_then(|v| v.get("activation"))).as_deref()
                != Some("systemd")
            || !cfg
                .get("host_bindings")
                .and_then(Value::as_arr)
                .is_some_and(|items| {
                    items.iter().any(|b| {
                        text(b.get("tenant_id")).as_deref() == Some(scope.tenant.as_str())
                            && text(b.get("project_id")).as_deref() == Some(scope.project.as_str())
                    })
                })
        {
            return Err(Error::Unavailable);
        }
        let port = cfg
            .get("approval")
            .and_then(|v| v.get("port"))
            .and_then(Value::as_int)
            .and_then(|p| u16::try_from(p).ok())
            .filter(|p| *p > 0)
            .ok_or(Error::Unavailable)?;
        let at = crate::source_lifecycle::local_time(guard)?;
        if at < now || at >= until {
            return Err(Error::Unavailable);
        }
        Ok(json::obj([
            ("port", Value::Int(i64::from(port))),
            ("landing", json::s(&format!("http://localhost:{port}/"))),
            ("config_digest", json::s(&self.digest)),
            ("admission_digest", json::s(&proof)),
        ]))
    }
}
