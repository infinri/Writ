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
fn label(text: &str, size: usize) -> bool {
    !text.is_empty() && text.chars().count() <= size && !text.chars().any(char::is_control)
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
                || !label(&host, 128)
                || !label(&version, 256)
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
    fn coverage(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        adapter: &str,
        after: i64,
        snapshot: Option<&str>,
    ) -> Result<Value> {
        let db = self.open()?;
        let now = crate::source_lifecycle::local_time(guard)?;
        let (host, version, digest, until): (String,String,String,i64) = db.query_row(
            "SELECT host,version,source_digest,valid_until FROM observed_integrations WHERE tenant=? AND project=? AND adapter=? AND observed_at<=? AND ?<valid_until",
            params![scope.tenant,scope.project,adapter,now,now], |r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)))
            .optional().map_err(|_|Error::Unavailable)?.ok_or(Error::NotFound)?;
        if snapshot.is_some_and(|s| s != digest) {
            return Err(Error::RevisionConflict);
        }
        if !label(&host, 128) || !label(&version, 256) || !ids::is_digest(&digest) {
            return Err(Error::Unavailable);
        }
        let mut query=db.prepare("SELECT capability,event,interceptor,can_observe,can_prevent,evidence_kind,test_id,tool_name,tool_variant,environment,ordinal FROM adapter_coverage
            WHERE tenant=? AND project=? AND adapter=? AND host_version=? AND source_digest=?
            AND ordinal>=? ORDER BY ordinal LIMIT 51").map_err(|_|Error::Unavailable)?;
        let mut source = query
            .query(params![
                scope.tenant,
                scope.project,
                adapter,
                version,
                digest,
                after
            ])
            .map_err(|_| Error::Unavailable)?;
        let mut rows = Vec::new();
        let mut next = Value::Null;
        while let Some(record) = source.next().map_err(|_| Error::Unavailable)? {
            let read = |i| record.get::<_, String>(i).map_err(|_| Error::Unavailable);
            let (event, interceptor, kind, test) = (read(1)?, read(2)?, read(5)?, read(6)?);
            let cap = record
                .get::<_, Option<String>>(0)
                .map_err(|_| Error::Unavailable)?;
            let ordinal = record.get::<_, i64>(10).map_err(|_| Error::Unavailable)?;
            if rows.len() == 50 {
                next = Value::Int(ordinal);
                break;
            }
            if cap.as_deref().is_some_and(|v| !label(v, 128))
                || !label(&test, 128)
                || !matches!(
                    event.as_str(),
                    "before_tool"
                        | "after_tool"
                        | "permission_prompt"
                        | "session_start"
                        | "session_end"
                        | "subagent_start"
                        | "subagent_end"
                )
                || !matches!(
                    interceptor.as_str(),
                    "none" | "hook" | "permission_prompt" | "broker_effect_path"
                )
                || !matches!(kind.as_str(), "fixture" | "observed")
            {
                return Err(Error::Unavailable);
            }
            let observe = record.get::<_, bool>(3).map_err(|_| Error::Unavailable)?;
            let prevent = record.get::<_, bool>(4).map_err(|_| Error::Unavailable)?;
            if (interceptor == "none" && (observe || prevent)) || (event == "after_tool" && prevent)
            {
                return Err(Error::Unavailable);
            }
            let optional = |column, limit| -> Result<Value> {
                let item = record
                    .get::<_, Option<String>>(column)
                    .map_err(|_| Error::Unavailable)?;
                if item.as_deref().is_some_and(|v| !label(v, limit)) {
                    return Err(Error::Unavailable);
                }
                Ok(item.as_deref().map_or(Value::Null, json::s))
            };
            rows.push(json::obj([
                ("tool_name", optional(7, 256)?),
                ("tool_variant", optional(8, 128)?),
                ("environment", optional(9, 256)?),
                ("capability", cap.as_deref().map_or(Value::Null, json::s)),
                ("event", json::s(&event)),
                ("interceptor", json::s(&interceptor)),
                ("can_observe", Value::Bool(observe)),
                ("can_prevent", Value::Bool(prevent)),
                ("evidence_kind", json::s(&kind)),
                ("test_id", json::s(&test)),
                (
                    "coverage",
                    json::s(if interceptor == "none" {
                        "UNMEDIATED"
                    } else if kind == "fixture" {
                        "UNVERIFIED"
                    } else {
                        "OBSERVED"
                    }),
                ),
            ]));
        }
        let at = crate::source_lifecycle::local_time(guard)?;
        if (rows.is_empty() && after == 0) || at < now || at >= until {
            return Err(Error::Unavailable);
        }
        Ok(json::obj([
            ("adapter", json::s(adapter)),
            ("host", json::s(&host)),
            ("host_version", json::s(&version)),
            ("observation_digest", json::s(&digest)),
            ("next", next),
            ("rows", Value::Arr(rows)),
        ]))
    }
    fn posture(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        installation: &str,
        offset: i64,
        snapshot: Option<&str>,
    ) -> Result<Value> {
        reports::posture(self, scope, guard, installation, offset, snapshot)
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
