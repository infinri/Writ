#![cfg(all(unix, feature = "promotion"))]

use evidence_catalog::{DurableCatalog, Observation, PromotionCatalog, ReadPin, Scope};
use std::{fs, fs::File};
use writ_broker::workflow::EvidenceCatalog;
use writ_kernel::json::Digest;

#[test]
fn current_admission_fences_every_digest_and_survives_catalog_restore() {
    let root = std::env::temp_dir().join(format!("writ-m7-promotion-{}", std::process::id()));
    let content = root.join("catalog");
    let authority = root.join("authority");
    fs::create_dir(&root).unwrap();
    fs::create_dir(&content).unwrap();
    fs::create_dir(&authority).unwrap();
    let scope = Scope {
        tenant: "test",
        project: "one",
    };
    let digest = Digest::of_bytes(b"test evidence");
    let other = Digest::of_bytes(b"excluded");
    let catalog = DurableCatalog::create(&content, 128).unwrap();
    let (_, generation) = catalog
        .record_and_refresh(
            0,
            scope,
            None,
            [b"test evidence".as_slice(), b"excluded"]
                .into_iter()
                .map(|bytes| {
                    (
                        bytes.to_vec(),
                        Observation {
                            source_ref: "test-input".into(),
                            observed_at_unix_secs: 1,
                        },
                    )
                })
                .collect(),
            &[digest.as_str()],
        )
        .unwrap();
    let snapshot = catalog.snapshot().unwrap();
    let first = ReadPin {
        checkpoint_revision: snapshot.revision(),
        checkpoint_digest: snapshot.checkpoint_digest(),
        scope,
        generation,
    };
    let original = fs::read(content.join("catalog.checkpoint")).unwrap();
    let source = PromotionCatalog::open(&content, &authority).unwrap();
    let resolve = |digests: &[&str]| source.resolve(scope.tenant, scope.project, digests);
    assert!(resolve(&[digest.as_str()]).is_err());
    source.admit(None, first).unwrap();
    assert!(source
        .resolve("other", scope.project, &[digest.as_str()])
        .is_err());
    assert!(source
        .resolve(scope.tenant, "other", &[digest.as_str()])
        .is_err());
    assert!(resolve(&[digest.as_str(), other.as_str()]).is_err());
    let locked = resolve(&[digest.as_str()]).unwrap();
    assert!(File::open(&authority).unwrap().try_lock().is_err());
    assert!(File::open(content.join("catalog.lock"))
        .unwrap()
        .try_lock()
        .is_err());
    drop(locked);
    let (_, second_generation) = catalog
        .refresh_generation(
            snapshot.revision(),
            scope,
            Some(generation),
            &[digest.as_str(), other.as_str()],
        )
        .unwrap();
    assert!(resolve(&[digest.as_str()]).is_err());
    let next = catalog.snapshot().unwrap();
    let second = ReadPin {
        checkpoint_revision: next.revision(),
        checkpoint_digest: next.checkpoint_digest(),
        scope,
        generation: second_generation,
    };
    assert!(source.admit(None, second).is_err());
    source.admit(Some(first), second).unwrap();
    source.admit(Some(first), second).unwrap();
    assert!(resolve(&[digest.as_str(), other.as_str()]).is_ok());
    // A complete, authentic old checkpoint is still stale after a stopped-store restore.
    fs::write(content.join("catalog.checkpoint"), original).unwrap();
    let reopened = PromotionCatalog::open(&content, &authority).unwrap();
    assert!(reopened
        .resolve(scope.tenant, scope.project, &[digest.as_str()])
        .is_err());
    assert!(reopened.admit(Some(second), first).is_err());
    fs::remove_dir_all(root).unwrap();
}
