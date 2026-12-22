use super::*;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Barrier;
use std::thread;

const SCOPE: Scope<'static> = Scope {
    tenant: "tenant",
    project: "project",
};
const OTHER_SCOPE: Scope<'static> = Scope {
    project: "other",
    ..SCOPE
};
static NEXT_DIR: AtomicUsize = AtomicUsize::new(0);

struct TestDirectory(PathBuf);

impl TestDirectory {
    fn create() -> Self {
        let sequence = NEXT_DIR.fetch_add(1, Ordering::Relaxed);
        let path =
            std::env::temp_dir().join(format!("writ-m7-catalog-{}-{sequence}", std::process::id()));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
}

impl Drop for TestDirectory {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn observation(source: &str) -> Observation {
    Observation {
        source_ref: source.to_owned(),
        observed_at_unix_secs: u64::MAX,
    }
}

#[test]
fn checkpoint_identity_distinguishes_states_at_the_same_revision() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 20).unwrap();
    store
        .record(0, SCOPE, b"first".to_vec(), observation("source"))
        .unwrap();
    let before = store.snapshot().unwrap();
    let (raw, attempted) = codec::encode(before.revision(), before.catalog()).unwrap();
    let readback = codec::decode(&raw).unwrap();
    assert_eq!(readback.checkpoint_digest(), &attempted);
    assert_eq!(before.checkpoint_digest(), &attempted);

    let other_directory = TestDirectory::create();
    let other = DurableCatalog::create(&other_directory.0, 20).unwrap();
    other
        .record(0, SCOPE, b"second".to_vec(), observation("source"))
        .unwrap();
    let other_snapshot = other.snapshot().unwrap();
    assert_eq!(before.revision(), other_snapshot.revision());
    assert_ne!(
        before.checkpoint_digest(),
        other_snapshot.checkpoint_digest()
    );

    let reopened = DurableCatalog::open(&directory.0).unwrap();
    let confirmed = reopened
        .confirm_commit(before.revision(), &attempted)
        .unwrap();
    assert_eq!(confirmed.checkpoint_digest(), &attempted);
    assert!(matches!(
        other.confirm_commit(before.revision(), &attempted),
        Err(DurableError::CheckpointMismatch { revision: 1 })
    ));
    assert!(matches!(
        reopened.confirm_commit(2, &attempted),
        Err(DurableError::StaleRevision { current: 1 })
    ));
    store
        .record(1, SCOPE, b"replacement".to_vec(), observation("source"))
        .unwrap();
    assert!(matches!(
        reopened.confirm_commit(before.revision(), &attempted),
        Err(DurableError::StaleRevision { current: 2 })
    ));
}

#[test]
fn advisory_reader_pins_a_verified_checkpoint_across_refresh() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 32).unwrap();
    let first = Digest::of_bytes(b"first entry");
    let next = Digest::of_bytes(b"next entry");
    let (revision, generation) = store
        .record_and_refresh(
            0,
            SCOPE,
            None,
            vec![(b"first entry".to_vec(), observation("first"))],
            &[first.as_str()],
        )
        .unwrap();
    let digest = store.snapshot().unwrap().checkpoint_digest().clone();
    let reader = store.snapshot_at(revision, &digest).unwrap();
    let index = reader.catalog().index_active(SCOPE, 2).unwrap();
    store
        .record_and_refresh(
            revision,
            SCOPE,
            Some(generation),
            vec![(b"next entry".to_vec(), observation("next"))],
            &[next.as_str()],
        )
        .unwrap();
    assert_eq!(index.revision(), generation);
    assert_eq!(
        index.retrieve("entry", 2, 32).unwrap()[0].evidence.digest(),
        &first
    );
    assert!(matches!(
        store.snapshot_at(revision, &digest),
        Err(DurableError::StaleRevision { current: 2 })
    ));
    assert!(matches!(
        store.snapshot_at(2, &digest),
        Err(DurableError::CheckpointMismatch { revision: 2 })
    ));
}

#[test]
fn reopens_scoped_payloads_and_generation_history() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 20).unwrap();
    assert!(matches!(
        DurableCatalog::create(&directory.0, 50),
        Err(DurableError::AlreadyInitialized)
    ));
    let bytes = b"exact \xff bytes";
    let (checkpoint, digest) = store
        .record(0, SCOPE, bytes.to_vec(), observation("first"))
        .unwrap();
    let (checkpoint, _) = store
        .record(checkpoint, SCOPE, bytes.to_vec(), observation("second"))
        .unwrap();
    let (checkpoint, first) = store
        .refresh_generation(checkpoint, SCOPE, None, &[digest.as_str()])
        .unwrap();
    let (checkpoint, second) = store
        .refresh_generation(checkpoint, SCOPE, Some(first), &[])
        .unwrap();
    let (checkpoint, third) = store
        .rollback_generation(checkpoint, SCOPE, second, first)
        .unwrap();
    let checkpoint = store
        .retire_generation(checkpoint, SCOPE, third, first)
        .unwrap();
    drop(store);

    let reopened = DurableCatalog::open(&directory.0).unwrap();
    let snapshot = reopened.snapshot().unwrap();
    assert_eq!(snapshot.revision(), checkpoint);
    let catalog = snapshot.catalog();
    assert_eq!(catalog.active_revision(SCOPE), Ok(Some(third)));
    assert_eq!(
        catalog.manifest(SCOPE, first),
        Err(GenerationError::UnknownRevision)
    );
    assert_eq!(catalog.manifest(SCOPE, second), Ok([].as_slice()));
    assert_eq!(catalog.manifest(SCOPE, third).unwrap(), &[digest.as_str()]);
    let payload = catalog.resolve_all(SCOPE, &[digest.as_str()]).unwrap()[0];
    assert_eq!(payload.payload(), bytes);
    assert_eq!(
        payload.observations(),
        &["first", "second"].into_iter().map(observation).collect()
    );
    assert_eq!(
        catalog.resolve_all(OTHER_SCOPE, &[digest.as_str()]),
        Err(CatalogError::Unavailable)
    );
    assert!(matches!(
        reopened.record(checkpoint, SCOPE, vec![0; 21], observation("too long")),
        Err(DurableError::Catalog(CatalogError::SizeLimit))
    ));
    assert_eq!(reopened.snapshot().unwrap().revision(), checkpoint);
}

#[test]
fn competing_handles_publish_only_one_update_from_an_expected_checkpoint() {
    let directory = TestDirectory::create();
    let left = DurableCatalog::create(&directory.0, 20).unwrap();
    let right = DurableCatalog::open(&directory.0).unwrap();
    let start = Barrier::new(2);
    let results = thread::scope(|scope| {
        let attempt = |store: &DurableCatalog, bytes: &[u8]| {
            start.wait();
            store.record(0, SCOPE, bytes.to_vec(), observation("source"))
        };
        let left = &left;
        let right = &right;
        let one = scope.spawn(move || attempt(left, b"left"));
        let two = scope.spawn(move || attempt(right, b"right"));
        [one.join().unwrap(), two.join().unwrap()]
    });
    assert_eq!(
        results
            .iter()
            .filter(|result| matches!(result, Ok((1, _))))
            .count(),
        1
    );
    assert_eq!(
        results
            .iter()
            .filter(|result| matches!(result, Err(DurableError::StaleRevision { current: 1 })))
            .count(),
        1
    );
    let snapshot = left.snapshot().unwrap();
    assert_eq!(snapshot.revision(), 1);
    assert_eq!(snapshot.catalog().tenants["tenant"]["project"].len(), 1);
}

#[test]
fn ingest_and_refresh_publish_together_and_refusal_discards_new_observations() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 20).unwrap();
    let first = Digest::of_bytes(b"first");
    let second = Digest::of_bytes(b"second");
    let (checkpoint, active) = store
        .record_and_refresh(
            0,
            SCOPE,
            None,
            vec![(b"first".to_vec(), observation("initial"))],
            &[first.as_str()],
        )
        .unwrap();
    assert_eq!((checkpoint, active), (1, 1));
    assert!(matches!(
        store.record_and_refresh(
            checkpoint,
            SCOPE,
            Some(active),
            vec![(b"second".to_vec(), observation("refused"))],
            &[second.as_str(), Digest::of_bytes(b"missing").as_str()],
        ),
        Err(DurableError::Generation(GenerationError::Catalog(
            CatalogError::Unavailable
        )))
    ));
    let reopened = DurableCatalog::open(&directory.0).unwrap();
    let snapshot = reopened.snapshot().unwrap();
    assert_eq!(snapshot.revision(), checkpoint);
    assert_eq!(snapshot.catalog().active_revision(SCOPE), Ok(Some(active)));
    assert_eq!(
        snapshot.catalog().resolve_all(SCOPE, &[second.as_str()]),
        Err(CatalogError::Unavailable)
    );

    let (checkpoint, active) = reopened
        .record_and_refresh(
            checkpoint,
            SCOPE,
            Some(active),
            vec![(b"second".to_vec(), observation("accepted"))],
            &[second.as_str(), first.as_str()],
        )
        .unwrap();
    assert_eq!((checkpoint, active), (2, 2));
    let snapshot = store.snapshot().unwrap();
    assert_eq!(snapshot.revision(), checkpoint);
    let evidence = snapshot
        .catalog()
        .resolve_all(SCOPE, &[second.as_str()])
        .unwrap();
    assert_eq!(
        evidence[0].observations(),
        &[observation("accepted")].into()
    );
    assert_eq!(snapshot.catalog().manifest(SCOPE, active).unwrap().len(), 2);
}

#[test]
fn retention_respects_scope_all_observations_and_inactive_manifests_after_reopen() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 20).unwrap();
    let old = || Observation {
        source_ref: "old".to_owned(),
        observed_at_unix_secs: 5,
    };
    let (checkpoint, expired) = store.record(0, SCOPE, b"expired".to_vec(), old()).unwrap();
    let (checkpoint, _) = store
        .record(checkpoint, OTHER_SCOPE, b"expired".to_vec(), old())
        .unwrap();
    let (checkpoint, fresh) = store
        .record(checkpoint, SCOPE, b"fresh".to_vec(), old())
        .unwrap();
    let (checkpoint, _) = store
        .record(
            checkpoint,
            SCOPE,
            b"fresh".to_vec(),
            Observation {
                source_ref: "fresh".to_owned(),
                observed_at_unix_secs: 10,
            },
        )
        .unwrap();
    let (checkpoint, pinned) = store
        .record(checkpoint, SCOPE, b"pinned".to_vec(), old())
        .unwrap();
    let (checkpoint, prior) = store
        .refresh_generation(checkpoint, SCOPE, None, &[pinned.as_str()])
        .unwrap();
    let (checkpoint, active) = store
        .refresh_generation(checkpoint, SCOPE, Some(prior), &[])
        .unwrap();
    let (next, removed) = store.expire_unpinned(checkpoint, SCOPE, 10).unwrap();
    assert_eq!(removed, 1);
    assert!(matches!(
        store.expire_unpinned(checkpoint, SCOPE, 10),
        Err(DurableError::StaleRevision { current }) if current == next
    ));
    drop(store);
    let reopened = DurableCatalog::open(&directory.0).unwrap();
    let snapshot = reopened.snapshot().unwrap();
    assert_eq!(snapshot.revision(), next);
    let catalog = snapshot.catalog();
    assert_eq!(
        catalog.resolve_all(SCOPE, &[expired.as_str()]),
        Err(CatalogError::Unavailable)
    );
    assert_eq!(
        catalog.resolve_all(SCOPE, &[fresh.as_str()]).unwrap()[0]
            .observations()
            .len(),
        2
    );
    assert!(catalog.resolve_all(SCOPE, &[pinned.as_str()]).is_ok());
    assert!(catalog
        .resolve_all(OTHER_SCOPE, &[expired.as_str()])
        .is_ok());
    let checkpoint = reopened
        .retire_generation(next, SCOPE, active, prior)
        .unwrap();
    let (_, removed) = reopened.expire_unpinned(checkpoint, SCOPE, 10).unwrap();
    assert_eq!(removed, 1);
    assert_eq!(
        reopened
            .snapshot()
            .unwrap()
            .catalog()
            .resolve_all(SCOPE, &[pinned.as_str()]),
        Err(CatalogError::Unavailable)
    );
}

#[test]
fn scoped_batch_is_atomic_and_returns_digests_in_ingestion_order() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 10).unwrap();
    let first = Digest::of_bytes(b"first");
    let second = Digest::of_bytes(b"second");
    assert!(matches!(
        store.record_batch(
            0,
            SCOPE,
            vec![
                (b"first".to_vec(), observation("one")),
                (b"second".to_vec(), observation(" ")),
            ],
        ),
        Err(DurableError::Catalog(CatalogError::InvalidObservation))
    ));
    let snapshot = store.snapshot().unwrap();
    assert_eq!(snapshot.revision(), 0);
    assert_eq!(
        snapshot.catalog().resolve_all(SCOPE, &[first.as_str()]),
        Err(CatalogError::Unavailable)
    );
    let (revision, digests) = store
        .record_batch(
            0,
            SCOPE,
            vec![
                (b"second".to_vec(), observation("one")),
                (b"first".to_vec(), observation("two")),
                (b"second".to_vec(), observation("three")),
            ],
        )
        .unwrap();
    assert_eq!(digests, [second.clone(), first.clone(), second.clone()]);
    assert_eq!(revision, 1);
    let reopened = DurableCatalog::open(&directory.0).unwrap();
    let snapshot = reopened.snapshot().unwrap();
    let rows = snapshot
        .catalog()
        .resolve_all(SCOPE, &[first.as_str(), second.as_str()])
        .unwrap();
    assert_eq!(rows[0].observations().len(), 1);
    assert_eq!(rows[1].observations().len(), 2);
}

#[test]
fn incomplete_staging_is_ignored_and_corrupt_commits_fail_closed() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 20).unwrap();
    fs::write(directory.0.join(STAGING), b"interrupted writer").unwrap();
    let reopened = DurableCatalog::open(&directory.0).unwrap();
    assert_eq!(reopened.snapshot().unwrap().revision(), 0);
    let (revision, _) = store
        .record(0, SCOPE, b"ready".to_vec(), observation("source"))
        .unwrap();
    assert!(!directory.0.join(STAGING).exists());
    assert_eq!(reopened.snapshot().unwrap().revision(), revision);
    let committed = directory.0.join(CHECKPOINT);
    let mut bytes = fs::read(&committed).unwrap();
    bytes[30] ^= 1;
    fs::write(&committed, &bytes).unwrap();
    assert!(matches!(
        reopened.snapshot(),
        Err(DurableError::InvalidCheckpoint)
    ));
    assert!(matches!(
        store.record(revision, SCOPE, vec![], observation("retry")),
        Err(DurableError::InvalidCheckpoint)
    ));
    assert_eq!(fs::read(committed).unwrap(), bytes);
}

#[test]
fn checksum_valid_checkpoint_with_wrong_payload_digest_is_rejected() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 20).unwrap();
    store
        .record(
            0,
            SCOPE,
            b"original payload".to_vec(),
            observation("source"),
        )
        .unwrap();
    let commit = directory.0.join(CHECKPOINT);
    let mut bytes = fs::read(&commit).unwrap();
    let checksum_start = bytes.len() - Digest::of_bytes(&[]).as_str().len();
    bytes.truncate(checksum_start);
    let offset = bytes
        .windows(b"original payload".len())
        .position(|window| window == b"original payload")
        .unwrap();
    bytes[offset] ^= 1;
    let checksum = Digest::of_bytes(&bytes);
    bytes.extend_from_slice(checksum.as_str().as_bytes());
    fs::write(commit, bytes).unwrap();
    assert!(matches!(
        DurableCatalog::open(&directory.0),
        Err(DurableError::InvalidCheckpoint)
    ));
}

#[test]
fn scoped_reader_fences_reload_and_keeps_caller_limits_for_every_query() {
    let directory = TestDirectory::create();
    let store = DurableCatalog::create(&directory.0, 128).unwrap();
    let records = ["term alone", "term", "term longer than budget"];
    let digests = records.map(|text| Digest::of_bytes(text.as_bytes()));
    let (_, generation) = store
        .record_and_refresh(
            0,
            SCOPE,
            None,
            records
                .iter()
                .map(|text| (text.as_bytes().to_vec(), observation("source")))
                .collect(),
            &digests.iter().map(|d| d.as_str()).collect::<Vec<_>>(),
        )
        .unwrap();
    let foreign = Digest::of_bytes(b"term foreign");
    let (checkpoint, _) = store
        .record_and_refresh(
            1,
            OTHER_SCOPE,
            None,
            vec![(b"term foreign".to_vec(), observation("other"))],
            &[foreign.as_str()],
        )
        .unwrap();
    let snapshot = store.snapshot().unwrap();
    let pin = ReadPin {
        scope: SCOPE,
        generation,
        checkpoint_revision: checkpoint,
        checkpoint_digest: snapshot.checkpoint_digest(),
    };
    let limits = ReadLimits {
        max_postings: 16,
        max_matches: 2,
        context_bytes: 14,
    };
    let ids = |reader: &ScopedReader<'_>| {
        reader
            .retrieve("term")
            .unwrap()
            .into_iter()
            .map(|hit| hit.evidence.digest().clone())
            .collect::<Vec<_>>()
    };
    let read =
        |pin, limits| DurableCatalog::with_scoped_reader(&directory.0, pin, limits, |r| ids(&r));
    let mut expected = vec![digests[0].clone(), digests[1].clone()];
    expected.sort_by(|a, b| a.as_str().cmp(b.as_str()));
    fs::remove_file(directory.0.join(LOCK)).unwrap();
    assert_eq!(read(pin, limits).unwrap(), expected);
    let serialized: ReadPin<'_, &str> = pin.into();
    assert_eq!(
        DurableCatalog::with_scoped_reader(&directory.0, serialized, limits, |r| ids(&r)).unwrap(),
        expected
    );
    assert!(matches!(
        DurableCatalog::with_scoped_reader(
            &directory.0,
            ReadPin {
                checkpoint_digest: "invalid",
                ..serialized
            },
            limits,
            |_| panic!("invalid checkpoint pin reached the query handler"),
        ),
        Err(DurableError::Catalog(CatalogError::InvalidDigest))
    ));
    assert!(!directory.0.join(LOCK).exists());
    assert_eq!(
        read(
            pin,
            ReadLimits {
                max_matches: 1,
                ..limits
            }
        )
        .unwrap(),
        expected[..1]
    );
    assert!(read(
        pin,
        ReadLimits {
            max_matches: 0,
            ..limits
        }
    )
    .unwrap()
    .is_empty());
    assert!(read(
        pin,
        ReadLimits {
            context_bytes: 3,
            ..limits
        }
    )
    .unwrap()
    .is_empty());
    assert_eq!(
        read(
            pin,
            ReadLimits {
                context_bytes: 4,
                ..limits
            }
        )
        .unwrap(),
        [digests[1].clone()]
    );
    assert!(matches!(
        read(
            pin,
            ReadLimits {
                max_postings: 0,
                ..limits
            }
        ),
        Err(DurableError::Generation(GenerationError::Catalog(
            CatalogError::SizeLimit
        )))
    ));
    DurableCatalog::with_scoped_reader(&directory.0, pin, limits, |reader| {
        assert!(reader.retrieve("unknown").unwrap().is_empty());
        assert_eq!(
            reader.retrieve(&"é".repeat(129)),
            Err(CatalogError::InvalidQuery)
        );
        store
            .refresh_generation(checkpoint, SCOPE, Some(generation), &[digests[1].as_str()])
            .unwrap();
        assert_eq!(ids(&reader), expected);
    })
    .unwrap();
    assert!(matches!(
        read(pin, limits),
        Err(DurableError::StaleRevision { .. })
    ));
    let current = store.snapshot().unwrap();
    let renewed = ReadPin {
        checkpoint_revision: current.revision(),
        checkpoint_digest: current.checkpoint_digest(),
        generation: generation + 1,
        ..pin
    };
    assert_eq!(read(renewed, limits).unwrap(), [digests[1].clone()]);
    assert!(matches!(
        read(
            ReadPin {
                generation,
                ..renewed
            },
            limits
        ),
        Err(DurableError::Generation(
            GenerationError::StaleActiveRevision
        ))
    ));
    assert!(matches!(
        read(
            ReadPin {
                checkpoint_digest: pin.checkpoint_digest,
                ..renewed
            },
            limits
        ),
        Err(DurableError::CheckpointMismatch { .. })
    ));
}

#[test]
fn source_erasure_candidate_preserves_shared_content_other_scopes_and_clean_rollback() {
    let dir = TestDirectory::create();
    let store = DurableCatalog::create(&dir.0, 64).unwrap();
    let (rev, ids) = store
        .record_batch(
            0,
            SCOPE,
            vec![
                (b"exclusive".to_vec(), observation("old")),
                (b"shared".to_vec(), observation("old")),
                (b"shared".to_vec(), observation("keep")),
                (b"unreferenced".to_vec(), observation("old")),
            ],
        )
        .unwrap();
    let (rev, _) = store
        .record(rev, OTHER_SCOPE, b"exclusive".to_vec(), observation("old"))
        .unwrap();
    let (rev, generation) = store
        .refresh_generation(rev, SCOPE, None, &[ids[1].as_str()])
        .unwrap();
    store
        .refresh_generation(
            rev,
            SCOPE,
            Some(generation),
            &[ids[0].as_str(), ids[1].as_str()],
        )
        .unwrap();
    let origins = ["old".to_owned()].into();
    let prepare = || {
        store
            .snapshot()
            .unwrap()
            .prepare_source_erasure(SCOPE, &origins)
            .unwrap()
            .unwrap()
    };
    let (bytes, digest) = prepare();
    assert_eq!(prepare().1, digest);
    let image = codec::decode(&bytes).unwrap();
    assert_eq!(image.checkpoint_digest(), &digest);
    let c = image.catalog();
    assert!(c.resolve_all(SCOPE, &[ids[0].as_str()]).is_err());
    assert!(c.resolve_all(SCOPE, &[ids[3].as_str()]).is_err());
    assert!(c.resolve_all(OTHER_SCOPE, &[ids[0].as_str()]).is_ok());
    let shared = c.resolve_all(SCOPE, &[ids[1].as_str()]).unwrap();
    assert_eq!(shared[0].observations(), &[observation("keep")].into());
    assert_eq!(c.manifest(SCOPE, 1).unwrap(), &[ids[1].to_string()]);
    assert!(c.manifest(SCOPE, 2).is_err());
    assert_eq!(c.manifest(SCOPE, 3).unwrap(), &[ids[1].to_string()]);
    let (resealed, _) = codec::decode(&bytes)
        .unwrap()
        .prepare_erasure_checkpoint(SCOPE, &origins, true)
        .unwrap()
        .unwrap();
    let resealed = codec::decode(&resealed).unwrap();
    assert_eq!(resealed.catalog().active_revision(SCOPE).unwrap(), Some(4));
    assert_eq!(
        resealed.catalog().manifest(SCOPE, 4).unwrap(),
        &[ids[1].to_string()]
    );
    assert!(image
        .prepare_source_erasure(SCOPE, &origins)
        .unwrap()
        .is_none());
    assert!(store
        .snapshot()
        .unwrap()
        .catalog()
        .resolve_all(SCOPE, &[ids[0].as_str()])
        .is_ok());
}
