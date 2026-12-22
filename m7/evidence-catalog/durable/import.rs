//! Prepare an isolated scoped import generation. Only the independent reader
//! publication can admit the resulting checkpoint.
use super::*;
use std::collections::BTreeSet;

impl DurableCatalog {
    /// Read the byte ceiling from the same pinned base used to prepare an import.
    pub fn import_payload_limit(
        directory: &Path,
        pin: ReadPin<'_, &str>,
    ) -> Result<usize, DurableError> {
        let snap = Self::at(directory)?
            .snapshot_at_digest(pin.checkpoint_revision, pin.checkpoint_digest)?;
        if snap
            .catalog
            .active_revision(pin.scope)
            .map_err(DurableError::Generation)?
            != Some(pin.generation)
        {
            return Err(DurableError::InvalidCheckpoint);
        }
        Ok(snap.catalog.max_evidence_bytes)
    }

    /// Extend an optional exact published generation in a separate, private
    /// job directory. An exact retry confirms the prepared checkpoint.
    pub fn prepare_import(
        destination: &Path,
        scope: Scope<'_>,
        base: Option<(&Path, ReadPin<'_, &str>)>,
        records: Vec<(Vec<u8>, Observation)>,
        initial_payload_limit: usize,
    ) -> Result<(u64, Digest, u64), DurableError> {
        Self::prepare_source_version(
            destination,
            scope,
            base,
            records,
            initial_payload_limit,
            &BTreeSet::new(),
        )
    }

    /// Build a newer source version while preserving shared content and
    /// dropping superseded observations from this separate scoped candidate.
    /// The original pinned store retains its history and rollback membership.
    pub fn prepare_source_version(
        destination: &Path,
        scope: Scope<'_>,
        base: Option<(&Path, ReadPin<'_, &str>)>,
        records: Vec<(Vec<u8>, Observation)>,
        initial_payload_limit: usize,
        superseded: &BTreeSet<String>,
    ) -> Result<(u64, Digest, u64), DurableError> {
        Self::validate_batch(scope, &records)?;
        let target = Self::at(destination)?;
        let (mut catalog, previous, revision) = if let Some((source, pin)) = base {
            let original = Self::at(source)?;
            if original.directory == target.directory || pin.scope != scope {
                return Err(DurableError::InvalidCheckpoint);
            }
            let snapshot =
                original.snapshot_at_digest(pin.checkpoint_revision, pin.checkpoint_digest)?;
            let mut catalog = snapshot.catalog;
            if catalog
                .active_revision(scope)
                .map_err(DurableError::Generation)?
                != Some(pin.generation)
            {
                return Err(DurableError::InvalidCheckpoint);
            }
            // Keep the selected scope's active content and predecessor revision.
            // Earlier rollback material remains in the original, untouched store.
            let active: BTreeSet<_> = catalog
                .manifest(scope, pin.generation)
                .map_err(DurableError::Generation)?
                .iter()
                .cloned()
                .collect();
            catalog.tenants.retain(|tenant, _| tenant == scope.tenant);
            if let Some(projects) = catalog.tenants.get_mut(scope.tenant) {
                projects.retain(|project, _| project == scope.project);
                if let Some(records) = projects.get_mut(scope.project) {
                    records.retain(|digest, _| active.contains(digest));
                }
            }
            catalog.generations.0.retain(|(tenant, project), history| {
                history
                    .manifests
                    .retain(|revision, _| *revision == pin.generation);
                tenant == scope.tenant && project == scope.project
            });
            (
                catalog,
                Some(pin.generation),
                snapshot
                    .revision
                    .checked_add(1)
                    .ok_or(DurableError::RevisionExhausted)?,
            )
        } else {
            (Catalog::new(initial_payload_limit), None, 1)
        };
        let mut members = BTreeSet::new();
        if let Some(generation) = previous {
            members.extend(
                catalog
                    .manifest(scope, generation)
                    .map_err(DurableError::Generation)?
                    .iter()
                    .cloned(),
            );
        }
        if !superseded.is_empty() {
            let entries = catalog
                .tenants
                .get_mut(scope.tenant)
                .and_then(|projects| projects.get_mut(scope.project))
                .ok_or(DurableError::InvalidCheckpoint)?;
            entries.retain(|digest, record| {
                record
                    .observations
                    .retain(|obs| !superseded.contains(&obs.source_ref));
                if record.observations.is_empty() {
                    members.remove(digest);
                    false
                } else {
                    true
                }
            });
        }
        members.extend(
            Self::apply_batch(&mut catalog, scope, records)?
                .into_iter()
                .map(|digest| digest.to_string()),
        );
        let manifest: Vec<_> = members.iter().map(String::as_str).collect();
        let generation = catalog
            .refresh_generation(scope, previous, &manifest)
            .map_err(DurableError::Generation)?;
        if let Some(old) = previous.filter(|_| !superseded.is_empty()) {
            catalog
                .retire_generation(scope, generation, old)
                .map_err(DurableError::Generation)?;
        }
        let _lock = target.lock()?;
        let (_, digest) = codec::encode(revision, &catalog)?;
        if target.directory.join(CHECKPOINT).try_exists()? {
            target.snapshot_at(revision, &digest)?;
            Self::sync_checkpoint_directory(&File::open(&target.directory)?, revision, &digest)?;
        } else {
            target.publish(revision, &catalog)?;
        }
        Ok((revision, digest, generation))
    }
}
