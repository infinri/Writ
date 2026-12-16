//! Local advisory retrieval. A trusted launcher fixes all pins and budgets
//! before supplying query bytes on standard input.

#![forbid(unsafe_code)]

use evidence_catalog::{DurableCatalog, ReadLimits, ReadPin, Scope, ScopedReader, SourceWindows};
use std::io::{self, BufRead, Read, Write};
use std::path::Path;
use std::process::ExitCode;
use writ_kernel::json::{self, Value};

fn write_matches(
    reader: &ScopedReader<'_>,
    raw: &[u8],
    inspection: Option<(ReadPin<'_, &str>, ReadLimits)>,
    windows: Option<&SourceWindows>,
    output: &mut impl Write,
) -> Result<(), &'static str> {
    let query = std::str::from_utf8(raw).map_err(|_| "query must be UTF-8")?;
    let result = reader.inspect(query).map_err(|_| "query refused")?;
    let mut records = Vec::with_capacity(result.matches.len());
    for hit in result.matches {
        let mut fields =
            json::Map::from([("digest".into(), json::s(hit.evidence.digest().as_str()))]);
        if inspection.is_some() {
            fields.insert("score_micros".into(), Value::Int(hit.score_micros as i64));
            fields.insert("matched_terms".into(), Value::Int(hit.matched_terms as i64));
            fields.insert(
                "matched_weight".into(),
                Value::Int(hit.matched_weight as i64),
            );
        } else {
            let payload =
                std::str::from_utf8(hit.evidence.payload()).map_err(|_| "non-text result")?;
            fields.insert("text".into(), json::s(payload));
        }
        records.push(Value::Obj(fields));
    }
    let document = if let Some((pin, limits)) = inspection {
        let mut fields = json::Map::from([
            (
                "contract".into(),
                json::s("writ-advisory-retrieval-inspection/1"),
            ),
            ("tenant".into(), json::s(pin.scope.tenant)),
            ("project".into(), json::s(pin.scope.project)),
            ("checkpoint_digest".into(), json::s(pin.checkpoint_digest)),
            (
                "checkpoint_revision".into(),
                json::s(&pin.checkpoint_revision.to_string()),
            ),
            ("generation".into(), json::s(&pin.generation.to_string())),
            (
                "match_limit".into(),
                json::s(&limits.max_matches.to_string()),
            ),
            (
                "context_byte_limit".into(),
                json::s(&limits.context_bytes.to_string()),
            ),
            (
                "eligible_candidates".into(),
                result
                    .eligible_candidates
                    .map_or(Value::Null, |n| Value::Int(n as i64)),
            ),
            (
                "abstention".into(),
                result.abstention.map_or(Value::Null, json::s),
            ),
            (
                "query_weight".into(),
                result
                    .query_weight
                    .map_or(Value::Null, |n| Value::Int(n as i64)),
            ),
            (
                "indexed_query_weight".into(),
                result
                    .indexed_query_weight
                    .map_or(Value::Null, |n| Value::Int(n as i64)),
            ),
            ("matches".into(), Value::Arr(records)),
        ]);
        if let Some(windows) = windows {
            let sources = windows
                .entries()
                .map(|(source, first, last)| {
                    Value::Obj(
                        [
                            ("source_ref".into(), json::s(source)),
                            ("observed_from".into(), json::s(&first.to_string())),
                            ("observed_through".into(), json::s(&last.to_string())),
                        ]
                        .into(),
                    )
                })
                .collect();
            fields.insert(
                "contract".into(),
                json::s("writ-advisory-retrieval-inspection/2"),
            );
            fields.insert("source_windows".into(), Value::Arr(sources));
        }
        Value::Obj(fields)
    } else {
        Value::Obj(
            [
                ("contract".into(), json::s("writ-advisory-retrieval/1")),
                ("matches".into(), Value::Arr(records)),
            ]
            .into(),
        )
    };
    let rendered = json::canonical(&document).map_err(|_| "result serialization failed")?;
    writeln!(output, "{rendered}").map_err(|_| "result write failed")
}

fn run(
    directory: &Path,
    arguments: &[String],
    mut input: impl BufRead,
    mut output: impl Write,
) -> Result<(), &'static str> {
    let usage = "usage: writ-evidence-read DIRECTORY TENANT PROJECT CHECKPOINT_REVISION CHECKPOINT_DIGEST GENERATION MAX_POSTINGS MAX_MATCHES CONTEXT_BYTES [--inspect] [--lines] [--no-sources | --source-window SOURCE FROM THROUGH ...]";
    let [tenant, project, revision, digest, generation, postings, matches, bytes, options @ ..] =
        arguments
    else {
        return Err(usage);
    };
    let mut inspect = false;
    let mut lines = false;
    let mut windows = None;
    let mut no_sources = false;
    let mut options = options.iter();
    while let Some(option) = options.next() {
        match option.as_str() {
            "--inspect" if !inspect => inspect = true,
            "--lines" if !lines => lines = true,
            "--no-sources" if windows.is_none() => {
                no_sources = true;
                windows = Some(SourceWindows::default());
            }
            "--source-window" if !no_sources => {
                let source = options.next().ok_or(usage)?;
                let first = options.next().ok_or(usage)?.parse().map_err(|_| usage)?;
                let last = options.next().ok_or(usage)?.parse().map_err(|_| usage)?;
                windows
                    .get_or_insert_with(SourceWindows::default)
                    .insert(source, first, last)
                    .map_err(|_| usage)?;
            }
            _ => return Err(usage),
        }
    }
    let pin = ReadPin {
        scope: Scope { tenant, project },
        checkpoint_revision: revision
            .parse()
            .map_err(|_| "invalid checkpoint revision")?,
        checkpoint_digest: digest.as_str(),
        generation: generation.parse().map_err(|_| "invalid generation")?,
    };
    let limits = ReadLimits {
        max_postings: postings.parse().map_err(|_| "invalid posting limit")?,
        max_matches: matches.parse().map_err(|_| "invalid match limit")?,
        context_bytes: bytes.parse().map_err(|_| "invalid context budget")?,
    };
    let windows = windows.as_ref();
    DurableCatalog::with_selected_reader(directory, pin, limits, windows, |reader| {
        let mut raw = Vec::new();
        if lines {
            loop {
                raw.clear();
                let count = input
                    .by_ref()
                    .take(ScopedReader::MAX_QUERY_BYTES as u64 + 1)
                    .read_until(b'\n', &mut raw)
                    .map_err(|_| "query read failed")?;
                if count == 0 {
                    return Ok(());
                }
                if raw.last() == Some(&b'\n') {
                    raw.pop();
                }
                write_matches(
                    &reader,
                    &raw,
                    inspect.then_some((pin, limits)),
                    windows,
                    &mut output,
                )?;
                output.flush().map_err(|_| "result write failed")?;
            }
        }
        input
            .take(ScopedReader::MAX_QUERY_BYTES as u64 + 1)
            .read_to_end(&mut raw)
            .map_err(|_| "query read failed")?;
        write_matches(
            &reader,
            &raw,
            inspect.then_some((pin, limits)),
            windows,
            &mut output,
        )
    })
    .map_err(|_| "catalog checkpoint or scoped index unavailable")?
}

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let Some(directory) = args.next() else {
        eprintln!("expected a catalog directory and its read bindings");
        return ExitCode::FAILURE;
    };
    let Ok(fields) = args
        .map(std::ffi::OsString::into_string)
        .collect::<Result<Vec<_>, _>>()
    else {
        eprintln!("read bindings must be UTF-8");
        return ExitCode::FAILURE;
    };
    match run(
        Path::new(&directory),
        &fields,
        io::stdin().lock(),
        io::stdout().lock(),
    ) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
