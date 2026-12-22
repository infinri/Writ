//! Offline adapter for the in-memory evidence catalog ranker.

use evidence_catalog::{Catalog, CatalogError, Observation, Scope};
use std::collections::BTreeMap;
use std::io::{self, Read};
use std::time::Instant;
use writ_kernel::ids;
use writ_kernel::json::{self, Digest, Map, Value};

mod weighted;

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

enum Candidate {
    Lexical,
    IndexedLexical,
    Weighted(weighted::Mode),
}

impl Candidate {
    fn name(&self) -> &'static str {
        match self {
            Self::Lexical => "v2-confidence-gated-bm25-phrase-scan/1",
            Self::IndexedLexical => "v2-active-index-confidence-gated-bm25-phrase/1",
            Self::Weighted(weighted::Mode::Bm25) => "v2-bm25/1",
            Self::Weighted(weighted::Mode::Coverage) => "v2-weighted-coverage/1",
            Self::Weighted(weighted::Mode::NoCutoff) => "v2-weighted-coverage-no-cutoff/1",
            Self::Weighted(weighted::Mode::Frequency) => "v2-weighted-frequency/1",
            Self::Weighted(weighted::Mode::FrequencyInflection) => {
                "v2-weighted-frequency-inflection/1"
            }
            Self::Weighted(weighted::Mode::FrequencyInflectionFallback) => {
                "v2-weighted-frequency-inflection-fallback/1"
            }
            Self::Weighted(weighted::Mode::FrequencyOrderedPairs) => {
                "v2-weighted-frequency-ordered-pairs/1"
            }
            Self::Weighted(weighted::Mode::FrequencyDocumentTitle) => {
                "v2-weighted-frequency-document-title/1"
            }
            Self::Weighted(weighted::Mode::FrequencyAdmittedDocumentTitle) => {
                "v2-weighted-frequency-admitted-document-title/1"
            }
            Self::Weighted(weighted::Mode::CoverageFrequency) => "v2-weighted-coverage-frequency/1",
        }
    }
}

fn run(raw: &[u8], candidate: Candidate) -> Result<Value, String> {
    let input = json::parse(raw).map_err(|error| error.to_string())?;
    let fields = object(&input)?;
    if string(fields, "contract")? != "writ-retrieval-benchmark-input/1" {
        return Err("unsupported input contract".to_owned());
    }
    let tenant = string(fields, "tenant")?;
    if !ids::is_id(tenant) {
        return Err("invalid workload tenant".to_owned());
    }
    let max_matches = integer(fields, "max_matches")?;
    let context_bytes = integer(fields, "context_bytes")?;
    let setup = Instant::now();
    let mut catalog = Catalog::new(MAX_INPUT_BYTES as usize);
    let mut membership = BTreeMap::<_, Vec<_>>::new();
    for entry in array(fields, "corpus")? {
        let entry = object(entry)?;
        let project = string(entry, "project")?;
        let digest = catalog
            .record(
                Scope { tenant, project },
                string(entry, "text")?.as_bytes().to_vec(),
                Observation {
                    source_ref: string(entry, "id")?.to_owned(),
                    observed_at_unix_secs: 0,
                },
            )
            .map_err(|error| format!("cannot record corpus entry: {error:?}"))?;
        if !matches!(candidate, Candidate::Lexical) {
            membership.entry(project).or_default().push(digest);
        }
    }
    for digests in membership.values_mut() {
        digests.sort_unstable();
        digests.dedup();
    }
    let mut active_indexes = BTreeMap::new();
    if matches!(candidate, Candidate::IndexedLexical) {
        for (&project, digests) in &membership {
            let references: Vec<_> = digests.iter().map(Digest::as_str).collect();
            catalog
                .refresh_generation(Scope { tenant, project }, None, &references)
                .map_err(|error| format!("cannot activate project {project}: {error:?}"))?;
        }
        for &project in membership.keys() {
            let index = catalog
                .index_active(Scope { tenant, project }, MAX_INPUT_BYTES as usize)
                .map_err(|error| format!("cannot build index for {project}: {error:?}"))?;
            active_indexes.insert(project, index);
        }
    }
    let mut indexes = BTreeMap::new();
    let mode = match candidate {
        Candidate::Weighted(mode) => mode,
        _ => weighted::Mode::Coverage,
    };
    for (project, digests) in membership
        .into_iter()
        .filter(|_| matches!(candidate, Candidate::Weighted(_)))
    {
        let references: Vec<_> = digests.iter().map(Digest::as_str).collect();
        let entries = catalog
            .resolve_all(Scope { tenant, project }, &references)
            .map_err(|error| format!("cannot index project {project}: {error:?}"))?;
        let project_mode = match mode {
            weighted::Mode::FrequencyDocumentTitle
            | weighted::Mode::FrequencyAdmittedDocumentTitle
                if project != "docs" =>
            {
                weighted::Mode::FrequencyOrderedPairs
            }
            _ => mode,
        };
        indexes.insert(project, weighted::WeightedIndex::new(entries, project_mode));
    }
    let empty_index = weighted::WeightedIndex::new(Vec::new(), mode);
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
        if !ids::is_id(scope.project) {
            return Err(format!("invalid project for case {id}"));
        }
        let start = Instant::now();
        let matches = if matches!(candidate, Candidate::Weighted(_)) {
            indexes.get(scope.project).unwrap_or(&empty_index).retrieve(
                query,
                max_matches,
                context_bytes,
            )
        } else if let Some(index) = active_indexes.get(scope.project) {
            index.retrieve(query, max_matches, context_bytes)
        } else {
            catalog.retrieve(scope, query, max_matches, context_bytes)
        };
        let (status, matches) = match matches {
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
        ("engine".to_owned(), Value::Str(candidate.name().to_owned())),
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
    let arguments: Vec<_> = std::env::args().skip(1).collect();
    let candidate = match arguments.as_slice() {
        [] => Candidate::Lexical,
        [argument] if argument == "--bm25" => Candidate::Weighted(weighted::Mode::Bm25),
        [argument] if argument == "--indexed-lexical" => Candidate::IndexedLexical,
        [argument] if argument == "--weighted-coverage" => {
            Candidate::Weighted(weighted::Mode::Coverage)
        }
        [argument] if argument == "--weighted-no-cutoff" => {
            Candidate::Weighted(weighted::Mode::NoCutoff)
        }
        [argument] if argument == "--weighted-frequency" => {
            Candidate::Weighted(weighted::Mode::Frequency)
        }
        [argument] if argument == "--weighted-frequency-inflection" => {
            Candidate::Weighted(weighted::Mode::FrequencyInflection)
        }
        [argument] if argument == "--weighted-frequency-inflection-fallback" => {
            Candidate::Weighted(weighted::Mode::FrequencyInflectionFallback)
        }
        [argument] if argument == "--weighted-frequency-ordered-pairs" => {
            Candidate::Weighted(weighted::Mode::FrequencyOrderedPairs)
        }
        [argument] if argument == "--weighted-frequency-document-title" => {
            Candidate::Weighted(weighted::Mode::FrequencyDocumentTitle)
        }
        [argument] if argument == "--weighted-frequency-admitted-document-title" => {
            Candidate::Weighted(weighted::Mode::FrequencyAdmittedDocumentTitle)
        }
        [argument] if argument == "--weighted-coverage-frequency" => {
            Candidate::Weighted(weighted::Mode::CoverageFrequency)
        }
        _ => {
            return Err(
                "usage: retrieval-lexical [--bm25 | --indexed-lexical | --weighted-coverage | --weighted-no-cutoff | --weighted-frequency | --weighted-coverage-frequency | --weighted-frequency-inflection | --weighted-frequency-inflection-fallback | --weighted-frequency-ordered-pairs | --weighted-frequency-document-title | --weighted-frequency-admitted-document-title]".to_owned(),
            );
        }
    };
    let mut raw = Vec::new();
    io::stdin()
        .take(MAX_INPUT_BYTES + 1)
        .read_to_end(&mut raw)
        .map_err(|error| error.to_string())?;
    if raw.len() as u64 > MAX_INPUT_BYTES {
        return Err("benchmark input is too large".to_owned());
    }
    let output = run(&raw, candidate)?;
    println!(
        "{}",
        json::canonical(&output).map_err(|error| error.to_string())?
    );
    Ok(())
}
