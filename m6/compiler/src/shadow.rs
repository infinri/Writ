//! Compare one previously observed V1 host verdict to the pure V2 decision.
use std::io::{self, Read, Write};
use writ_kernel::{
    commands, ids,
    json::{self, obj, s, Digest, Value},
};

const LIMIT: u64 = 1024 * 1024;

fn field<'a>(value: &'a Value, name: &str) -> Result<&'a str, String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("missing {name}"))
}

fn compare(raw: &[u8]) -> Result<(Value, bool), String> {
    let envelope = json::parse(raw).map_err(|e| e.to_string())?;
    let input = envelope.get("v2_input").ok_or("missing v2_input")?;
    let request = input.get("request").ok_or("missing request")?;
    let v1 = envelope
        .get("v1_observation")
        .ok_or("missing v1_observation")?;
    if envelope.as_obj().map(|m| m.len()) != Some(3)
        || field(&envelope, "contract")? != "writ-shadow-decision/1"
        || v1.as_obj().map(|m| m.len()) != Some(6)
        || input.as_obj().map(|m| m.len()) != Some(4)
        || ["bundle", "state_revision", "now"]
            .iter()
            .any(|k| input.get(k).is_none())
    {
        return Err("unexpected shadow input fields".into());
    }
    let tenant = field(request, "tenant_id")?;
    let project = field(request, "project_id")?;
    let source = field(v1, "source_commit")?;
    let request_digest = Digest::of_bytes(
        json::canonical(request)
            .map_err(|e| e.to_string())?
            .as_bytes(),
    );
    if !ids::is_id(tenant)
        || !ids::is_id(project)
        || field(v1, "tenant")? != tenant
        || field(v1, "project")? != project
        || field(v1, "request_sha256")? != request_digest.as_str()
        || source.len() != 40
        || !source
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        || !ids::is_digest(field(v1, "evidence_sha256")?)
    {
        return Err("observation does not bind the source, scope and request".into());
    }
    // A silent hook, missing evidence, or an unavailable observer cannot be an affirmative match.
    // The caller supplies the final host observation, not one intermediate hook's opinion.
    let observed = field(v1, "outcome")?;
    if !matches!(
        observed,
        "allow" | "deny" | "require_approval" | "unobserved"
    ) {
        return Err("unknown V1 observation".into());
    }
    let decision = json::parse(commands::decide(input.to_json_text().as_bytes()).as_bytes())
        .map_err(|e| e.to_string())?;
    let status = field(&decision, "status")?;
    let result =
        if observed == "unobserved" || !matches!(status, "allow" | "deny" | "require_approval") {
            "inconclusive"
        } else if observed == status {
            "match"
        } else {
            "divergence"
        };
    let report = obj([
        ("contract", s("writ-shadow-comparison/1")),
        ("input_sha256", s(Digest::of_bytes(raw).as_str())),
        ("v1_observation", v1.clone()),
        ("v2_decision", decision),
        ("comparison", s(result)),
        ("runtime_authority", Value::Bool(false)),
    ]);
    Ok((report, result == "match"))
}

pub(super) fn compare_stdin(expected: &str) -> Result<bool, String> {
    let mut raw = Vec::new();
    io::stdin()
        .lock()
        .take(LIMIT + 1)
        .read_to_end(&mut raw)
        .map_err(|e| e.to_string())?;
    if raw.len() as u64 > LIMIT {
        return Err("shadow capture exceeds 1 MiB".into());
    }
    if !ids::is_digest(expected) || Digest::of_bytes(&raw).as_str() != expected {
        return Err("capture differs from its independently retained digest".into());
    }
    let (report, matches) = compare(&raw)?;
    writeln!(io::stdout().lock(), "{}", report.to_json_text()).map_err(|e| e.to_string())?;
    Ok(matches)
}
