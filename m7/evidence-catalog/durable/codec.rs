use super::{Catalog, DurableError, Snapshot};
use crate::{generations::History, Digest, Evidence, Observation, ProjectCatalog, Scope};
use std::collections::{BTreeMap, BTreeSet};

pub(super) const MAX_BYTES: u64 = 64 * 1024 * 1024;
const HEADER: &[u8] = b"writ-evidence-checkpoint/1\n";
const DIGEST_BYTES: usize = 71;

/// Budget one proposed payload and observation as a distinct checkpoint record.
pub(super) fn batch_record_bytes(payload: &[u8], observation: &Observation) -> usize {
    const RECORD_FIELDS: usize = DIGEST_BYTES + 4 * size_of::<u64>();
    RECORD_FIELDS
        .saturating_add(payload.len())
        .saturating_add(observation.source_ref.len())
}

fn invalid() -> DurableError {
    DurableError::InvalidCheckpoint
}

struct Encoder(Vec<u8>);

impl Encoder {
    fn append(&mut self, bytes: &[u8]) -> Result<(), DurableError> {
        if bytes.len() > MAX_BYTES as usize - self.0.len() {
            return Err(DurableError::CheckpointLimit);
        }
        self.0.extend_from_slice(bytes);
        Ok(())
    }

    fn number(&mut self, value: u64) -> Result<(), DurableError> {
        self.append(&value.to_be_bytes())
    }

    fn field(&mut self, value: &[u8]) -> Result<(), DurableError> {
        self.number(value.len() as u64)?;
        self.append(value)
    }

    fn text(&mut self, value: &str) -> Result<(), DurableError> {
        self.field(value.as_bytes())
    }
}

pub(super) fn encode(revision: u64, catalog: &Catalog) -> Result<(Vec<u8>, Digest), DurableError> {
    let mut out = Encoder(Vec::new());
    out.append(HEADER)?;
    out.number(revision)?;
    out.number(catalog.max_evidence_bytes as u64)?;
    out.number(catalog.tenants.len() as u64)?;
    for (tenant, projects) in &catalog.tenants {
        out.text(tenant)?;
        out.number(projects.len() as u64)?;
        for (project, entries) in projects {
            out.text(project)?;
            out.number(entries.len() as u64)?;
            for evidence in entries.values() {
                out.append(evidence.digest.as_str().as_bytes())?;
                out.field(&evidence.payload)?;
                out.number(evidence.observations.len() as u64)?;
                for observation in &evidence.observations {
                    out.text(&observation.source_ref)?;
                    out.number(observation.observed_at_unix_secs)?;
                }
            }
        }
    }

    out.number(catalog.generations.0.len() as u64)?;
    for ((tenant, project), history) in &catalog.generations.0 {
        out.text(tenant)?;
        out.text(project)?;
        out.number(history.active.ok_or_else(invalid)?)?;
        out.number(history.manifests.len() as u64)?;
        for (revision, digests) in &history.manifests {
            out.number(*revision)?;
            out.number(digests.len() as u64)?;
            for digest in digests {
                out.append(digest.as_bytes())?;
            }
        }
    }
    let digest = Digest::of_bytes(&out.0);
    out.append(digest.as_str().as_bytes())?;
    Ok((out.0, digest))
}

struct Decoder<'a>(&'a [u8]);

impl<'a> Decoder<'a> {
    fn take(&mut self, length: usize) -> Result<&'a [u8], DurableError> {
        let (value, remainder) = self.0.split_at_checked(length).ok_or_else(invalid)?;
        self.0 = remainder;
        Ok(value)
    }

    fn number(&mut self) -> Result<u64, DurableError> {
        Ok(u64::from_be_bytes(
            self.take(8)?.try_into().map_err(|_| invalid())?,
        ))
    }

    fn field(&mut self, limit: usize) -> Result<&'a [u8], DurableError> {
        let length = usize::try_from(self.number()?).map_err(|_| invalid())?;
        if length > limit {
            return Err(invalid());
        }
        self.take(length)
    }

    fn text(&mut self, limit: usize) -> Result<&'a str, DurableError> {
        std::str::from_utf8(self.field(limit)?).map_err(|_| invalid())
    }

    fn digest(&mut self) -> Result<&'a str, DurableError> {
        std::str::from_utf8(self.take(DIGEST_BYTES)?).map_err(|_| invalid())
    }

    fn identifier(&mut self) -> Result<&'a str, DurableError> {
        let value = self.text(64)?;
        if !crate::ids::is_id(value) {
            return Err(invalid());
        }
        Ok(value)
    }

    fn entries(&mut self, max_payload: usize) -> Result<ProjectCatalog, DurableError> {
        let mut entries = BTreeMap::new();
        for _ in 0..self.number()? {
            let expected = self.digest()?;
            let payload = self.field(max_payload)?;
            let digest = Digest::of_bytes(payload);
            if digest.as_str() != expected {
                return Err(invalid());
            }
            let mut observations = BTreeSet::new();
            for _ in 0..self.number()? {
                let observation = Observation {
                    source_ref: self.text(crate::MAX_SOURCE_REF_BYTES)?.to_owned(),
                    observed_at_unix_secs: self.number()?,
                };
                if !observation.is_valid() || !observations.insert(observation) {
                    return Err(invalid());
                }
            }
            if observations.is_empty() {
                return Err(invalid());
            }
            let evidence = Evidence {
                digest,
                payload: payload.to_vec(),
                observations,
            };
            if entries.insert(expected.to_owned(), evidence).is_some() {
                return Err(invalid());
            }
        }
        if entries.is_empty() {
            return Err(invalid());
        }
        Ok(entries)
    }

    fn history(&mut self, catalog: &Catalog, scope: Scope<'_>) -> Result<History, DurableError> {
        let active = self.number()?;
        let project = catalog.project(scope).map_err(|_| invalid())?;
        let mut manifests = BTreeMap::new();
        for _ in 0..self.number()? {
            let revision = self.number()?;
            let mut digests = Vec::new();
            for _ in 0..self.number()? {
                let digest = self.digest()?;
                // Entry decoding already verified the payload behind each key.
                if !project.is_some_and(|entries| entries.contains_key(digest))
                    || digests.last().is_some_and(|last| *last >= digest)
                {
                    return Err(invalid());
                }
                digests.push(digest);
            }
            if revision == 0
                || manifests
                    .insert(revision, digests.into_iter().map(str::to_owned).collect())
                    .is_some()
            {
                return Err(invalid());
            }
        }
        if manifests.last_key_value().map(|(latest, _)| *latest) != Some(active) {
            return Err(invalid());
        }
        Ok(History {
            active: Some(active),
            manifests,
        })
    }
}

pub(super) fn decode(bytes: &[u8]) -> Result<Snapshot, DurableError> {
    if bytes.len() as u64 > MAX_BYTES {
        return Err(DurableError::CheckpointLimit);
    }
    let content_length = bytes.len().checked_sub(DIGEST_BYTES).ok_or_else(invalid)?;
    let (content, claimed) = bytes.split_at(content_length);
    let checkpoint_digest = Digest::of_bytes(content);
    if checkpoint_digest.as_str().as_bytes() != claimed {
        return Err(invalid());
    }
    let mut input = Decoder(content.strip_prefix(HEADER).ok_or_else(invalid)?);
    let revision = input.number()?;
    let max_payload = usize::try_from(input.number()?).map_err(|_| invalid())?;
    let mut catalog = Catalog::new(max_payload);
    for _ in 0..input.number()? {
        let tenant = input.identifier()?;
        let mut projects = BTreeMap::new();
        for _ in 0..input.number()? {
            let project = input.identifier()?;
            if projects
                .insert(project.to_owned(), input.entries(max_payload)?)
                .is_some()
            {
                return Err(invalid());
            }
        }
        if projects.is_empty()
            || catalog
                .tenants
                .insert(tenant.to_owned(), projects)
                .is_some()
        {
            return Err(invalid());
        }
    }
    for _ in 0..input.number()? {
        let tenant = input.identifier()?;
        let project = input.identifier()?;
        let history = input.history(&catalog, Scope { tenant, project })?;
        if catalog
            .generations
            .0
            .insert((tenant.to_owned(), project.to_owned()), history)
            .is_some()
        {
            return Err(invalid());
        }
    }
    if !input.0.is_empty() {
        return Err(invalid());
    }
    Ok(Snapshot {
        revision,
        checkpoint_digest,
        catalog,
    })
}
