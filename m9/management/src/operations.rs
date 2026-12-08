//! Read current inventory and measurements from the designated observation owner.
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use std::{
    path::PathBuf,
    time::{Duration, Instant},
};
use writ_kernel::{
    ids,
    json::{self, Value},
};
use writ_policy_management_lab::{Error, OperationsBoundary, PinnedPrincipal, Result, Scope};

#[path = "operational_reports.rs"]
mod reports;

pub struct Observer {
    pub path: PathBuf,
    pub identity: String,
    pub generation: String,
}
impl Observer {
    pub(crate) fn open(&self) -> Result<Connection> {
        if !self.path.is_absolute() || !ids::is_id(&self.identity) || !ids::is_id(&self.generation)
        {
            return Err(Error::Unavailable);
        }
        let mut db = Connection::open_with_flags(
            &self.path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(|_| Error::Unavailable)?;
        db.busy_timeout(Duration::from_millis(100))
            .map_err(|_| Error::Unavailable)?;
        let start = Instant::now();
        db.progress_handler(500, Some(move || start.elapsed() >= Duration::from_secs(1)))
            .map_err(|_| Error::Unavailable)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN")
            .map_err(|_| Error::Unavailable)?;
        let ok:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM installation_observer,pragma_application_id,pragma_user_version,pragma_journal_mode WHERE single=1 AND identity=? AND generation=? AND application_id=1465012035 AND user_version=1 AND journal_mode IN ('delete','truncate','persist'))",params![self.identity,self.generation],|r|r.get(0)).map_err(|_|Error::Unavailable)?;
        if !ok {
            return Err(Error::Unavailable);
        }
        Ok(db)
    }
}
impl OperationsBoundary for Observer {
    fn integrations(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        term: &str,
        limit: usize,
    ) -> Result<Vec<Value>> {
        let db = self.open()?;
        let now = crate::source_lifecycle::local_time(guard)?;
        let mut query=db.prepare("SELECT adapter,host,version,source_digest,valid_until FROM observed_integrations WHERE tenant=? AND project=? AND observed_at<=? AND ?<valid_until AND (instr(lower(adapter),lower(?))>0 OR instr(lower(host),lower(?))>0) ORDER BY adapter LIMIT ?").map_err(|_|Error::Unavailable)?;
        let mut rows = query
            .query(params![
                scope.tenant,
                scope.project,
                now,
                now,
                term,
                term,
                i64::try_from(limit).map_err(|_| Error::InvalidRequest)?
            ])
            .map_err(|_| Error::Unavailable)?;
        let mut hits = Vec::new();
        let mut until = i64::MAX;
        while let Some(row) = rows.next().map_err(|_| Error::Unavailable)? {
            let id: String = row.get(0).map_err(|_| Error::Unavailable)?;
            let host: String = row.get(1).map_err(|_| Error::Unavailable)?;
            let version: String = row.get(2).map_err(|_| Error::Unavailable)?;
            let digest: String = row.get(3).map_err(|_| Error::Unavailable)?;
            until = until.min(row.get(4).map_err(|_| Error::Unavailable)?);
            if !ids::is_id(&id)
                || !ids::is_id(&host)
                || !ids::is_id(&version)
                || !ids::is_digest(&digest)
            {
                return Err(Error::Unavailable);
            }
            hits.push(json::obj([
                ("adapter", json::s(&id)),
                ("host", json::s(&host)),
                ("version", json::s(&version)),
                ("observation_digest", json::s(&digest)),
            ]));
        }
        let at = crate::source_lifecycle::local_time(guard)?;
        if at < now || at >= until {
            return Err(Error::Unavailable);
        }
        Ok(hits)
    }
    fn metrics(&self, scope: &Scope, guard: &dyn PinnedPrincipal, window: i64) -> Result<Value> {
        reports::metrics(self, scope, guard, window)
    }
    fn warnings(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        class: Option<&str>,
        after: Option<&str>,
        snapshot: Option<&str>,
    ) -> Result<Value> {
        reports::warnings(self, scope, guard, class, after, snapshot)
    }
    fn health(&self, scope: &Scope, guard: &dyn PinnedPrincipal) -> Result<Value> {
        let db = self.open()?;
        let mut rows = Vec::new();
        let now = crate::source_lifecycle::local_time(guard)?;
        for component in ["kernel", "broker", "adapters", "indexes", "graph"] {
            let reading:Option<(String,i64,i64,String)>=db.query_row("SELECT status,checked_at,interval_seconds,source_digest FROM component_health WHERE tenant=? AND project=? AND component=?",params![scope.tenant,scope.project,component],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))).optional().map_err(|_|Error::Unavailable)?;
            let (status, checked, interval) = if let Some((status, at, interval, digest)) = reading
            {
                if !ids::is_digest(&digest) || at > now || !(1..=86400).contains(&interval) {
                    return Err(Error::Unavailable);
                }
                (
                    if now - at > 2 * interval {
                        "UNKNOWN".into()
                    } else {
                        status
                    },
                    Value::Int(at),
                    Value::Int(interval),
                )
            } else {
                ("UNKNOWN".into(), Value::Null, Value::Null)
            };
            rows.push(json::obj([
                ("component", json::s(component)),
                ("status", json::s(&status)),
                ("checked_at", checked),
                ("interval_seconds", interval),
            ]));
        }
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        Ok(json::obj([
            ("advisory", Value::Bool(true)),
            ("observed_at", Value::Int(now)),
            ("components", Value::Arr(rows)),
        ]))
    }
}
