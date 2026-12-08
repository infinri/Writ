//! Local advisory retrieval. A trusted launcher fixes all pins and budgets
//! before supplying query bytes on standard input.

#![forbid(unsafe_code)]

use evidence_catalog::{DurableCatalog, ReadLimits, ReadPin, Scope, ScopedReader};
use std::io::{self, BufRead, Read, Write};
use std::path::Path;
use std::process::ExitCode;
use writ_kernel::json::{self, Value};

fn write_matches(
    reader: &ScopedReader<'_>,
    raw: &[u8],
    output: &mut impl Write,
) -> Result<(), &'static str> {
    let query = std::str::from_utf8(raw).map_err(|_| "query must be UTF-8")?;
    let found = reader.retrieve(query).map_err(|_| "query refused")?;
    let mut records = Vec::with_capacity(found.len());
    for hit in found {
        let payload = std::str::from_utf8(hit.evidence.payload()).map_err(|_| "non-text result")?;
        records.push(Value::Obj(
            [
                (
                    "digest".into(),
                    Value::Str(hit.evidence.digest().as_str().to_owned()),
                ),
                ("text".into(), Value::Str(payload.to_owned())),
            ]
            .into(),
        ));
    }
    let document = Value::Obj(
        [
            (
                "contract".into(),
                Value::Str("writ-advisory-retrieval/1".into()),
            ),
            ("matches".into(), Value::Arr(records)),
        ]
        .into(),
    );
    let rendered = json::canonical(&document).map_err(|_| "result serialization failed")?;
    writeln!(output, "{rendered}").map_err(|_| "result write failed")
}

fn run(
    directory: &Path,
    arguments: &[String],
    mut input: impl BufRead,
    mut output: impl Write,
) -> Result<(), &'static str> {
    let (fields, lines) = match arguments.split_last() {
        Some((option, fields)) if option == "--lines" => (fields, true),
        _ => (arguments, false),
    };
    let [tenant, project, revision, digest, generation, postings, matches, bytes] = fields else {
        return Err("usage: writ-evidence-read DIRECTORY TENANT PROJECT CHECKPOINT_REVISION CHECKPOINT_DIGEST GENERATION MAX_POSTINGS MAX_MATCHES CONTEXT_BYTES [--lines]");
    };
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
    DurableCatalog::with_scoped_reader(directory, pin, limits, |reader| {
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
                write_matches(&reader, &raw, &mut output)?;
                output.flush().map_err(|_| "result write failed")?;
            }
        }
        input
            .take(ScopedReader::MAX_QUERY_BYTES as u64 + 1)
            .read_to_end(&mut raw)
            .map_err(|_| "query read failed")?;
        write_matches(&reader, &raw, &mut output)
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
