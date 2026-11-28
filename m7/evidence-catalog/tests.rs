use super::*;

const SCOPE: Scope<'_> = Scope {
    tenant: "tenant-a",
    project: "project-a",
};
const OTHER_PROJECT: Scope<'_> = Scope {
    tenant: "tenant-a",
    project: "project-b",
};
const OTHER_TENANT: Scope<'_> = Scope {
    tenant: "tenant-b",
    project: "project-a",
};

fn observe(reference: &str) -> Observation {
    Observation {
        source_ref: reference.to_owned(),
        observed_at_unix_secs: 123,
    }
}

#[test]
fn scope_uses_the_shared_catalog_identifier_grammar() {
    let mut catalog = Catalog::new(100);
    let valid = Scope {
        tenant: "0_tenant",
        project: "project-1",
    };
    assert!(catalog
        .record(valid, b"sample".to_vec(), observe("Fixture"))
        .is_ok());
    for tenant in ["UPPER", "tenant.with.dot", " tenant", &"a".repeat(65)] {
        assert_eq!(
            catalog.resolve_all(Scope { tenant, ..valid }, &[]),
            Err(CatalogError::InvalidScope)
        );
    }
}

#[test]
fn content_addressing_preserves_bytes_and_scoped_provenance() {
    let mut catalog = Catalog::new(100);
    let bytes = b"exact bytes\n".to_vec();
    let expected = Digest::of_bytes(&bytes);
    for source in ["Fixture A", "Fixture B", "Fixture A"] {
        assert_eq!(
            catalog.record(SCOPE, bytes.clone(), observe(source)),
            Ok(expected.clone())
        );
    }
    assert_eq!(
        catalog.resolve_all(OTHER_PROJECT, &[expected.as_str()]),
        Err(CatalogError::Unavailable)
    );
    assert_eq!(
        catalog.resolve_all(OTHER_TENANT, &[expected.as_str()]),
        Err(CatalogError::Unavailable)
    );
    catalog
        .record(OTHER_TENANT, bytes.clone(), observe("Different tenant"))
        .unwrap();

    let evidence = catalog.resolve_all(SCOPE, &[expected.as_str()]).unwrap()[0];
    assert_eq!(evidence.digest(), &expected);
    assert_eq!(evidence.payload(), bytes);
    assert_eq!(
        evidence.observations(),
        &BTreeSet::from([observe("Fixture A"), observe("Fixture B")])
    );
    let other = catalog
        .resolve_all(OTHER_TENANT, &[expected.as_str()])
        .unwrap()[0];
    assert_eq!(
        other.observations(),
        &BTreeSet::from([observe("Different tenant")])
    );
}

#[test]
fn resolution_is_atomic_and_refuses_corruption() {
    let mut catalog = Catalog::new(100);
    let known = catalog
        .record(SCOPE, b"intact".to_vec(), observe("Fixture"))
        .unwrap();
    let unknown = Digest::of_bytes(b"missing");
    assert_eq!(
        catalog.resolve_all(SCOPE, &[known.as_str(), unknown.as_str()]),
        Err(CatalogError::Unavailable),
    );
    assert_eq!(
        catalog.resolve_all(SCOPE, &["sha256:bad"]),
        Err(CatalogError::InvalidDigest)
    );
    let entry = catalog
        .tenants
        .get_mut(SCOPE.tenant)
        .unwrap()
        .get_mut(SCOPE.project)
        .unwrap()
        .get_mut(known.as_str())
        .unwrap();
    entry.payload.push(0);
    assert_eq!(
        catalog.resolve_all(SCOPE, &[known.as_str()]),
        Err(CatalogError::Integrity)
    );
}

#[test]
fn advisory_retrieval_respects_scope_matching_and_budget() {
    let mut catalog = Catalog::new(100);
    let best = b"Safe release";
    catalog
        .record(SCOPE, b"release".to_vec(), observe("Matches once"))
        .unwrap();
    catalog
        .record(SCOPE, best.to_vec(), observe("Matches twice"))
        .unwrap();
    catalog
        .record(
            OTHER_PROJECT,
            b"safe release private".to_vec(),
            observe("Different project"),
        )
        .unwrap();
    catalog
        .record(
            OTHER_TENANT,
            b"safe release secret".to_vec(),
            observe("Different tenant"),
        )
        .unwrap();
    catalog
        .record(SCOPE, b"safe \xff".to_vec(), observe("Not UTF-8"))
        .unwrap();

    let matches = catalog
        .retrieve(SCOPE, "RELEASE safe release", 3, best.len())
        .unwrap();
    assert_eq!(matches.len(), 1);
    assert_eq!(matches[0].evidence.payload(), best);
    assert_eq!(matches[0].matched_terms, 2);
    assert!(catalog
        .retrieve(SCOPE, "priv secret", 3, 100)
        .unwrap()
        .is_empty());
    assert!(catalog.retrieve(SCOPE, " # ", 3, 100).unwrap().is_empty());
    assert!(catalog
        .retrieve(SCOPE, "release", 0, 100)
        .unwrap()
        .is_empty());
    assert!(catalog.retrieve(SCOPE, "release", 3, 0).unwrap().is_empty());
}

#[test]
fn same_score_is_ordered_by_digest_regardless_of_insertion_order() {
    let mut catalog = Catalog::new(100);
    let first = b"review tomorrow";
    let second = b"review today";
    let mut digests = [Digest::of_bytes(first), Digest::of_bytes(second)];
    digests.sort();
    for bytes in [second.as_slice(), first.as_slice()] {
        catalog
            .record(SCOPE, bytes.to_vec(), observe("Fixture"))
            .unwrap();
    }
    let matched: Vec<_> = catalog
        .retrieve(SCOPE, "review", 2, 100)
        .unwrap()
        .iter()
        .map(|item| item.evidence.digest().clone())
        .collect();
    assert_eq!(matched, digests);
}

#[test]
fn malformed_scope_observation_and_oversized_input_are_refused() {
    let mut catalog = Catalog::new(4);
    assert_eq!(
        catalog.record(
            Scope {
                project: "",
                ..SCOPE
            },
            b"okay".to_vec(),
            observe("Fixture")
        ),
        Err(CatalogError::InvalidScope),
    );
    assert_eq!(
        catalog.record(SCOPE, b"okay".to_vec(), observe(" ")),
        Err(CatalogError::InvalidObservation)
    );
    assert_eq!(
        catalog.record(SCOPE, b"large".to_vec(), observe("Fixture")),
        Err(CatalogError::SizeLimit)
    );
    assert_eq!(
        catalog.retrieve(SCOPE, &"é".repeat(129), 3, 100),
        Err(CatalogError::InvalidQuery)
    );
    assert!(catalog.tenants.is_empty());
}
