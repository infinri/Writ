//! Scoped filtered exports. The recipient retains the commitment outside the archive.
use crate::{Error, Result, Scope};
use writ_kernel::json::{self, Map, Value};

const CONTRACT: &str = "writ-filtered-audit/1";

fn commitment(value: &Value) -> Result<String> {
    Ok(json::digest(value)
        .map_err(|_| Error::InvalidRequest)?
        .as_str()
        .to_owned())
}

fn chain(header: &Value, events: &[Value]) -> Result<(Vec<Value>, String)> {
    let mut previous = commitment(header)?;
    let mut links = Vec::new();
    for event in events {
        previous = commitment(&json::obj([
            ("previous", json::s(&previous)),
            ("record", event.clone()),
        ]))?;
        links.push(json::s(&previous));
    }
    Ok((links, previous))
}

pub(crate) fn archive(scope: &Scope, filters: Map, events: Vec<Value>) -> Result<Value> {
    let header = json::obj([
        ("contract", json::s(CONTRACT)),
        ("tenant", json::s(&scope.tenant)),
        ("project", json::s(&scope.project)),
        ("filter", Value::Obj(filters)),
        (
            "count",
            Value::Int(i64::try_from(events.len()).map_err(|_| Error::LimitExceeded)?),
        ),
    ]);
    let (links, root) = chain(&header, &events)?;
    let document = json::obj([
        ("header", header),
        ("events", Value::Arr(events)),
        ("links", Value::Arr(links)),
    ]);
    // The same document fits the authenticated verify request on both paths.
    if json::canonical(&document)
        .map_err(|_| Error::Unavailable)?
        .len()
        > 32 * 1024
    {
        return Err(Error::LimitExceeded);
    }
    Ok(json::obj([
        ("archive", document),
        ("commitment", json::s(&root)),
    ]))
}

pub fn verify(document: &Value, expected: &str, scope: Option<&Scope>) -> Result<Value> {
    let invalid = Error::InvalidRequest;
    if !writ_kernel::ids::is_digest(expected) || document.as_obj().map(Map::len) != Some(3) {
        return Err(invalid);
    }
    let header = document.get("header").ok_or(invalid)?;
    let text = |name| header.get(name).and_then(Value::as_str).ok_or(invalid);
    if header.as_obj().map(Map::len) != Some(5)
        || text("contract")? != CONTRACT
        || !crate::valid_label(text("tenant")?)
        || !crate::valid_label(text("project")?)
    {
        return Err(invalid);
    }
    if let Some(scope) = scope {
        if text("tenant")? != scope.tenant || text("project")? != scope.project {
            return Err(Error::NotFound);
        }
    }
    let filters = header
        .get("filter")
        .and_then(Value::as_obj)
        .ok_or(invalid)?;
    let after = filters
        .get("after")
        .and_then(Value::as_int)
        .ok_or(invalid)?;
    let through = filters
        .get("through")
        .and_then(Value::as_int)
        .ok_or(invalid)?;
    let events = document
        .get("events")
        .and_then(Value::as_arr)
        .ok_or(invalid)?;
    if !(0..=through).contains(&after)
        || events.len() > 500
        || header.get("count").and_then(Value::as_int) != i64::try_from(events.len()).ok()
    {
        return Err(invalid);
    }
    let mut sequence = after;
    for event in events {
        let next = event
            .get("sequence")
            .and_then(Value::as_int)
            .ok_or(invalid)?;
        if next <= sequence || next > through {
            return Err(invalid);
        }
        sequence = next;
    }
    let (links, root) = chain(header, events)?;
    if root != expected || document.get("links") != Some(&Value::Arr(links)) {
        return Err(invalid);
    }
    Ok(json::obj([
        ("verified", Value::Bool(true)),
        ("commitment", json::s(expected)),
        ("header", header.clone()),
    ]))
}
