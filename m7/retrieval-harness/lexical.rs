//! Offline adapter for the in-memory evidence catalog ranker.

use evidence_catalog::{Catalog, CatalogError, Observation, Scope};
use std::io::{self, Read};
use std::time::Instant;
use writ_kernel::json::{self, Digest, Map, Value};

const MAX_INPUT_BYTES: u64 = 16 * 1024 * 1024;

fn object(value: &Value) -> Result<&Map, String> {
    value.as_obj().ok_or_else(|| "expected object".to_owned())
}

fn string<'a>(fields: &'a Map, name: &str) -> Result<&'a str, String> {
    fields
        .get(name)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("missing string {name}"))
}

fn array<'a>(fields: &'a Map, name: &str) -> Result<&'a [Value], String> {
    fields
        .get(name)
        .and_then(Value::as_arr)
        .ok_or_else(|| format!("missing array {name}"))
}

fn integer(fields: &Map, name: &str) -> Result<usize, String> {
    fields
        .get(name)
        .and_then(Value::as_int)
        .and_then(|value| usize::try_from(value).ok())
        .ok_or_else(|| format!("missing nonnegative integer {name}"))
}

fn metrics_number(value: u128) -> Value {
    i64::try_from(value)
        .ok()
        .filter(|&value| value <= json::MAX_SAFE_INTEGER)
        .map_or(Value::Null, Value::Int)
}

fn peak_rss_kib() -> Value {
    std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|status| {
            status.lines().find_map(|line| {
                line.strip_prefix("VmHWM:")?
                    .split_whitespace()
                    .next()?
                    .parse()
                    .ok()
            })
        })
        .map_or(Value::Null, metrics_number)
}

fn run(raw: &[u8]) -> Result<Value, String> {
    let input = json::parse(raw).map_err(|error| error.to_string())?;
    let fields = object(&input)?;
    if string(fields, "contract")? != "writ-retrieval-benchmark-input/1" {
        return Err("unsupported input contract".to_owned());
    }
    let tenant = string(fields, "tenant")?;
    let max_matches = integer(fields, "max_matches")?;
    let context_bytes = integer(fields, "context_bytes")?;
    let setup = Instant::now();
    let mut catalog = Catalog::new(MAX_INPUT_BYTES as usize);
    for entry in array(fields, "corpus")? {
        let entry = object(entry)?;
        catalog
            .record(
                Scope {
                    tenant,
                    project: string(entry, "project")?,
                },
                string(entry, "text")?.as_bytes().to_vec(),
                Observation {
                    source_ref: string(entry, "id")?.to_owned(),
                    observed_at_unix_secs: 0,
                },
            )
            .map_err(|error| format!("cannot record corpus entry: {error:?}"))?;
    }
    let setup_ns = metrics_number(setup.elapsed().as_nanos());
    let mut results = Vec::new();
    for case in array(fields, "queries")? {
        let case = object(case)?;
        let id = string(case, "case_id")?;
        let query = string(case, "query")?;
        let scope = Scope {
            tenant,
            project: string(case, "project")?,
        };
        let start = Instant::now();
        let (status, matches) = match catalog.retrieve(scope, query, max_matches, context_bytes) {
            Ok(matches) => ("completed", matches),
            Err(CatalogError::InvalidQuery) => ("query_limit", Vec::new()),
            Err(error) => return Err(format!("cannot rank case {id}: {error:?}")),
        };
        let latency_ns = metrics_number(start.elapsed().as_nanos());
        let mut ids = Vec::new();
        for item in matches {
            // The projection prefixes each payload with its case-sensitive corpus ID.
            let observations = item.evidence.observations();
            let mut sources = observations.iter();
            let (Some(source), None) = (sources.next(), sources.next()) else {
                return Err("expected one source per projected payload".to_owned());
            };
            ids.push(Value::Str(source.source_ref.clone()));
        }
        results.push(Value::Obj(Map::from([
            ("case_id".to_owned(), Value::Str(id.to_owned())),
            ("ids".to_owned(), Value::Arr(ids)),
            ("latency_ns".to_owned(), latency_ns),
            ("status".to_owned(), Value::Str(status.to_owned())),
        ])));
    }
    Ok(Value::Obj(Map::from([
        (
            "contract".to_owned(),
            Value::Str("writ-retrieval-benchmark-run/1".to_owned()),
        ),
        (
            "engine".to_owned(),
            Value::Str("v2-lexical-fixture".to_owned()),
        ),
        (
            "input_digest".to_owned(),
            Value::Str(Digest::of_bytes(raw).as_str().to_owned()),
        ),
        ("results".to_owned(), Value::Arr(results)),
        ("setup_ns".to_owned(), setup_ns),
        ("peak_rss_kib".to_owned(), peak_rss_kib()),
    ])))
}

fn main() -> Result<(), String> {
    let mut raw = Vec::new();
    io::stdin()
        .take(MAX_INPUT_BYTES + 1)
        .read_to_end(&mut raw)
        .map_err(|error| error.to_string())?;
    if raw.len() as u64 > MAX_INPUT_BYTES {
        return Err("benchmark input is too large".to_owned());
    }
    let output = run(&raw)?;
    println!(
        "{}",
        json::canonical(&output).map_err(|error| error.to_string())?
    );
    Ok(())
}
