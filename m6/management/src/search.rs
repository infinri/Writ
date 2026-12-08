//! Federate advisory discovery through the same current scoped owners as
//! individual reads. Missing owners report incomplete coverage.
use super::*;

use rusqlite::params;

fn contains(text: &str, term: &str) -> bool {
    text.to_ascii_lowercase()
        .contains(&term.to_ascii_lowercase())
}

fn id(value: &Value, name: &str) -> Result<String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or(Error::Unavailable)
}

fn rows(v: &Value, key: &str) -> Result<Vec<Value>> {
    v.get(key)
        .and_then(Value::as_arr)
        .map(<[Value]>::to_vec)
        .ok_or(Error::Unavailable)
}

impl Service<'_> {
    pub(crate) fn search(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        term: &str,
        limit: usize,
    ) -> Result<Value> {
        let principal = guard.principal();
        let groups = std::thread::scope(|threads| -> Result<json::Map> {
            let mut groups = json::Map::new();
            let mut collect = |kind: &str, found: Result<Vec<Value>>| -> Result<()> {
                let value = match found {
                    Ok(mut hits) => {
                        let more = hits.len() > limit;
                        hits.truncate(limit);
                        json::obj([
                            ("available", Value::Bool(true)),
                            ("more", Value::Bool(more)),
                            ("matches", Value::Arr(hits)),
                        ])
                    }
                    Err(Error::Unauthorized | Error::NotFound) => return Ok(()),
                    Err(Error::Unavailable | Error::LimitExceeded | Error::RevisionConflict) => {
                        json::obj([("available", Value::Bool(false))])
                    }
                    Err(e) => return Err(e),
                };
                groups.insert(kind.into(), value);
                Ok(())
            };
            // The isolated Recall child owns only its configured read-only store.
            // Keep the caller's authorization fence on this thread through the join.
            let recall = authorize_viewer(principal, scope).is_ok().then(|| {
                let reader = self.memory;
                threads.spawn(move || {
                    let page = reader.ok_or(Error::Unavailable)?.read(
                        scope,
                        memory::MemoryRead::List {
                            limit: limit as i64 + 1,
                            cursor: None,
                            query: Some(term.to_owned()),
                        },
                    )?;
                    rows(&page, "memories")?
                        .iter()
                        .map(|v| Ok(json::obj([("memory_id", json::s(&id(v, "id")?))])))
                        .collect()
                })
            });
            for kind in [
                "audit",
                "rules",
                "contracts",
                "knowledge",
                "users",
                "integrations",
            ] {
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                collect(kind, self.search_class(scope, guard, kind, term, limit))?;
            }
            if let Some(recall) = recall {
                collect("memories", recall.join().map_err(|_| Error::Unavailable)?)?;
            }
            Ok(groups)
        })?;
        if principal.realm != Realm::Management || !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        Ok(json::obj([
            ("advisory", Value::Bool(true)),
            ("groups", Value::Obj(groups)),
        ]))
    }

    fn search_class(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        kind: &str,
        term: &str,
        limit: usize,
    ) -> Result<Vec<Value>> {
        let principal = guard.principal();
        let cap = i64::try_from(limit + 1).map_err(|_| Error::InvalidRequest)?;
        let reference = |name: &str, value: &str| json::obj([(name, json::s(value))]);
        match kind {
            "audit" => {
                authorize_audit(principal, scope)?;
                let page = self.audit.ok_or(Error::Unavailable)?.query(
                    scope,
                    audit::AuditOperation::Search,
                    json::Map::from([
                        ("query".into(), json::s(term)),
                        ("limit".into(), Value::Int(cap)),
                    ]),
                )?;
                rows(&page, "events")?
                    .iter()
                    .map(|v| Ok(reference("event_id", &id(v, "event_id")?)))
                    .collect()
            }
            "rules" => {
                authorize(principal, scope, false)?;
                let conn = self.store.connection(false)?;
                let mut query=conn.prepare("SELECT draft,max(revision) FROM draft_versions WHERE tenant=? AND project=? AND instr(lower(draft),lower(?))>0 GROUP BY draft ORDER BY draft LIMIT ?").map_err(|_|Error::Unavailable)?;
                let iter = query
                    .query_map(params![scope.tenant, scope.project, term, cap], |r| {
                        Ok(json::obj([
                            ("id", json::s(&r.get::<_, String>(0)?)),
                            ("revision", Value::Int(r.get(1)?)),
                        ]))
                    })
                    .map_err(|_| Error::Unavailable)?;
                iter.collect::<std::result::Result<_, _>>()
                    .map_err(|_| Error::Unavailable)
            }
            "contracts" => {
                authorize(principal, scope, false)?;
                Ok(contracts::core_catalog()
                    .iter()
                    .filter_map(|v| {
                        let id = v.get("contract_id")?.as_str()?;
                        contains(id, term).then(|| reference("contract_id", id))
                    })
                    .take(limit + 1)
                    .collect())
            }
            "knowledge" => {
                authorize_viewer(principal, scope)?;
                self.knowledge
                    .ok_or(Error::Unavailable)?
                    .search_sources(scope, term, limit + 1)
            }
            "users" => guard.search_subjects(scope, term, cap),
            "integrations" => {
                authorize_viewer(principal, scope)?;
                self.operations.ok_or(Error::Unavailable)?.integrations(
                    scope,
                    guard,
                    term,
                    limit + 1,
                )
            }
            _ => Err(Error::InvalidRequest),
        }
    }
}
