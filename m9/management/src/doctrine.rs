//! Read committed V1 doctrine edges from one admitted M7 generation.
//! Upload history supplies chunk locations. Only the selected catalog supplies content.
use evidence_catalog::ScopedReader;
use rusqlite::{params, OptionalExtension, Transaction};
use serde_json::Value as Doc;
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::{Error, Result, Scope};

struct Reader<'a, 'tx, 'catalog> {
    tx: &'a Transaction<'tx>,
    catalog: &'a ScopedReader<'catalog>,
    scope: &'a Scope,
    job: &'a str,
    version: String,
    observed: u64,
    source: String,
    remaining_bytes: usize,
    remaining_chunks: usize,
    remaining_lookups: usize,
}

impl Reader<'_, '_, '_> {
    fn record(&mut self, id: &str) -> Result<Doc> {
        self.remaining_lookups = self
            .remaining_lookups
            .checked_sub(1)
            .ok_or(Error::LimitExceeded)?;
        let path = format!("records/{}.json", Digest::of_bytes(id.as_bytes()).hex());
        let mut statement = self.tx.prepare(
            "SELECT offset,byte_count,digest,file_digest FROM knowledge_import_chunks WHERE job=? AND path=? ORDER BY offset LIMIT 257"
        ).map_err(|_| Error::Unavailable)?;
        let mut rows = statement
            .query(params![self.job, path])
            .map_err(|_| Error::Unavailable)?;
        let mut raw = Vec::new();
        let mut file = None;
        while let Some(row) = rows.next().map_err(|_| Error::Unavailable)? {
            let offset = usize::try_from(row.get::<_, i64>(0).map_err(|_| Error::Unavailable)?)
                .map_err(|_| Error::Unavailable)?;
            let count = usize::try_from(row.get::<_, i64>(1).map_err(|_| Error::Unavailable)?)
                .map_err(|_| Error::Unavailable)?;
            let digest: String = row.get(2).map_err(|_| Error::Unavailable)?;
            let expected: String = row.get(3).map_err(|_| Error::Unavailable)?;
            if offset != raw.len() || file.as_ref().is_some_and(|sha| sha != &expected) {
                return Err(Error::Unavailable);
            }
            self.remaining_chunks = self
                .remaining_chunks
                .checked_sub(1)
                .ok_or(Error::LimitExceeded)?;
            self.remaining_bytes = self
                .remaining_bytes
                .checked_sub(count)
                .ok_or(Error::LimitExceeded)?;
            let chunk = self
                .catalog
                .selected_payload(&digest, &self.source, self.observed)
                .map_err(|_| Error::NotFound)?;
            if chunk.len() != count {
                return Err(Error::Unavailable);
            }
            raw.extend_from_slice(chunk);
            file = Some(expected);
        }
        let file = file.ok_or(Error::NotFound)?;
        if Digest::of_bytes(&raw).as_str() != file {
            return Err(Error::Unavailable);
        }
        let doc: Doc = serde_json::from_slice(&raw).map_err(|_| Error::NotFound)?;
        if doc["contract"] != "writ-v1-catalog-record/1"
            || doc["scope"]["tenant"] != self.scope.tenant
            || doc["scope"]["project"] != self.scope.project
            || doc["legacy_id"] != id
            || doc["origin"]["commit"] != self.version
        {
            return Err(Error::NotFound);
        }
        Ok(doc)
    }
}

pub(crate) fn neighbors(
    tx: &Transaction<'_>,
    scope: &Scope,
    catalog: &ScopedReader<'_>,
    job: &str,
    node: &str,
    limit: usize,
) -> Result<Value> {
    let (version,observed): (String, i64) = tx.query_row(
        "SELECT source_version, started FROM knowledge_import_jobs WHERE tenant=? AND project=? AND job=? AND state='indexed' AND source='v1-corpus'",
        params![scope.tenant,scope.project,job], |row| Ok((row.get(0)?,row.get(1)?))
    ).optional().map_err(|_| Error::Unavailable)?.ok_or(Error::NotFound)?;
    let mut reader = Reader {
        tx,
        catalog,
        scope,
        job,
        version,
        observed: u64::try_from(observed).map_err(|_| Error::Unavailable)?,
        source: format!("import/{job}"),
        remaining_bytes: 512 * 1024,
        remaining_chunks: 256,
        remaining_lookups: 128,
    };
    let doc = reader.record(node)?;
    if doc["disposition"] != "advisory_knowledge" {
        return Err(Error::NotFound);
    }
    let edges = doc["relationships"].as_array().ok_or(Error::Unavailable)?;
    let mut result = Vec::new();
    let mut truncated = false;
    for edge in edges {
        if edge["source"] != node || edge["disposition"] != "advisory" {
            continue;
        }
        let target = edge["target"].as_str().ok_or(Error::Unavailable)?;
        let other = match reader.record(target) {
            Ok(d) => d,
            Err(Error::NotFound) => continue,
            Err(e) => return Err(e),
        };
        if other["disposition"] != "advisory_knowledge" || other["origin"] != doc["origin"] {
            continue;
        }
        if result.len() == limit {
            truncated = true;
            break;
        }
        result.push(json::obj([
            ("target", json::s(target)),
            (
                "type",
                json::s(edge["type"].as_str().ok_or(Error::Unavailable)?),
            ),
            (
                "properties_sha256",
                json::s(
                    edge["properties_sha256"]
                        .as_str()
                        .ok_or(Error::Unavailable)?,
                ),
            ),
        ]));
    }
    Ok(json::obj([
        ("legacy_id", json::s(node)),
        ("source_version", json::s(&reader.version)),
        ("job", json::s(job)),
        ("relationships", Value::Arr(result)),
        ("truncated", Value::Bool(truncated)),
    ]))
}
