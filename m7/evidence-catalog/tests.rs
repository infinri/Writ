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
fn phrase_reorders_only_budgeted_qualified_hits() {
    let mut catalog = Catalog::new(2048);
    let repeated = "ledger entry ledger entry ledger entry";
    let quotation = "The ledger for the entry is authoritative even in a long explanation.";
    let ids = [repeated, quotation].map(|text| {
        catalog
            .record(SCOPE, text.as_bytes().to_vec(), observe("manual"))
            .unwrap()
    });
    catalog
        .refresh_generation(SCOPE, None, &ids.each_ref().map(Digest::as_str))
        .unwrap();
    let index = catalog.index_active(SCOPE, 32).unwrap();
    let query = "ledger for the entry";
    let hits = index.retrieve(query, 2, 256).unwrap();
    assert_eq!(hits[0].evidence.digest(), &ids[1]);
    assert!(hits[1].score_micros > hits[0].score_micros);
    assert_eq!(hits, catalog.retrieve(SCOPE, query, 2, 256).unwrap());
    assert_eq!(hits[..1], index.retrieve(query, 1, 256).unwrap());
    assert_eq!(
        index.retrieve(query, 1, repeated.len()).unwrap()[0]
            .evidence
            .digest(),
        &ids[0]
    );
    assert!(index.retrieve("for the absent", 2, 256).unwrap().is_empty());
}

#[test]
fn supplementary_hits_require_a_budgeted_full_query_match() {
    let mut catalog = Catalog::new(1024);
    let primary = "alpha beta gamma delta ".repeat(5);
    let secondary = "alpha beta";
    let weak = "gamma gamma gamma";
    let ids = [primary.as_str(), secondary, weak].map(|payload| {
        catalog
            .record(SCOPE, payload.as_bytes().to_vec(), observe("source"))
            .unwrap()
    });
    catalog
        .refresh_generation(SCOPE, None, &ids.each_ref().map(Digest::as_str))
        .unwrap();
    let index = catalog.index_active(SCOPE, 7).unwrap();
    let query = "alpha beta gamma delta novel1 novel2 novel3 novel4 novel5 novel6";
    let full = index.inspect_page(query, 3, 256, Some((None, 3))).unwrap();
    assert_eq!(full.abstention, None);
    assert_eq!(
        full.matches
            .iter()
            .map(|hit| hit.evidence.digest())
            .collect::<Vec<_>>(),
        [&ids[0], &ids[1]]
    );
    assert_eq!(full.candidates.len(), 2);
    let full_weight = full.query_weight.unwrap();
    let known_weight = full.indexed_query_weight.unwrap();
    let first = &full.matches[0];
    let extra = &full.matches[1];
    assert!(first.matched_weight * 4 >= full_weight);
    assert!(extra.matched_weight * 4 < full_weight);
    assert!(extra.matched_weight * 4 >= known_weight);
    assert_eq!(extra.matched_terms, 2);
    assert!(first.score_micros > 0 && extra.score_micros > 0);
    // A secondary result can fit by itself, but can never replace required evidence.
    let limited = index.inspect(query, 3, secondary.len()).unwrap();
    assert_eq!(limited.abstention, Some("no_payload_fits"));
    assert_eq!(limited.eligible_candidates, Some(0));
    assert!(limited.matches.is_empty());
    let single = index.retrieve(query, 1, 256).unwrap();
    assert_eq!(single[0].evidence.digest(), &ids[0]);
    let no_anchor = format!("{query} novel7 novel8 novel9 novel10 novel11 novel12");
    let empty = index.inspect(&no_anchor, 3, 256).unwrap();
    assert_eq!(empty.abstention, Some("insufficient_evidence"));
    assert!(empty.matches.is_empty());
}

#[test]
fn rare_terms_outrank_common_terms_within_the_authorized_selection() {
    let mut catalog = Catalog::new(128);
    let mut members = Vec::new();
    for payload in [
        "map one",
        "map two",
        "map three",
        "map four",
        "map five",
        "map six",
        "map seven",
        "ledger",
    ] {
        members.push(
            catalog
                .record(SCOPE, payload.as_bytes().to_vec(), observe("allowed"))
                .unwrap(),
        );
    }
    for i in 0..12 {
        members.push(
            catalog
                .record(
                    SCOPE,
                    format!("ledger hidden {i}").into_bytes(),
                    observe("hidden"),
                )
                .unwrap(),
        );
    }
    let manifest: Vec<_> = members.iter().map(Digest::as_str).collect();
    catalog.refresh_generation(SCOPE, None, &manifest).unwrap();
    let mut windows = SourceWindows::default();
    windows.insert("allowed", 123, 123).unwrap();
    let selected = catalog.index_selected(SCOPE, 32, Some(&windows)).unwrap();
    let answer = selected.inspect("ledger map", 5, 128).unwrap();
    assert_eq!(answer.matches[0].evidence.payload(), b"ledger");
    assert_eq!(answer.matches[0].matched_terms, 1);
    assert_eq!(answer.eligible_candidates, Some(8));
    let weak = selected
        .inspect("map uncommon absent missing", 5, 128)
        .unwrap();
    assert_eq!(weak.abstention, Some("insufficient_evidence"));
    assert_eq!(weak.eligible_candidates, Some(0));
    assert!(weak.matches.is_empty());
}

#[test]
fn only_admitted_observations_break_relevance_ties() {
    let mut catalog = Catalog::new(128);
    let mut record = |text: &str, source: &str, at| {
        catalog
            .record(
                SCOPE,
                text.as_bytes().to_vec(),
                Observation {
                    source_ref: source.into(),
                    observed_at_unix_secs: at,
                },
            )
            .unwrap()
    };
    let preferred = record("needle old", "manual", 1);
    let newer = record("needle new", "manual", 3);
    let low = record("needle newer", "other", 9);
    record("needle newer", "manual", 24); // outside the publisher's admitted window
    let strongest = record("needle known", "other", 9);
    let ids = [&preferred, &newer, &low, &strongest].map(Digest::as_str);
    catalog.refresh_generation(SCOPE, None, &ids).unwrap();
    let mut windows = SourceWindows::default();
    windows.insert_ranked("manual", 0, 10, 2).unwrap();
    windows.insert_ranked("other", 0, 10, 1).unwrap();
    let index = catalog.index_selected(SCOPE, 32, Some(&windows)).unwrap();
    let answer = index.retrieve("needle known", 4, 100).unwrap();
    assert_eq!(
        answer
            .iter()
            .map(|hit| hit.evidence.digest())
            .collect::<Vec<_>>(),
        [&strongest, &newer, &preferred, &low]
    );
    assert_eq!(
        windows
            .preferred_observation(answer[3].evidence)
            .unwrap()
            .source_ref,
        "other"
    );
}

#[test]
fn active_index_matches_scan_for_one_verified_generation() {
    let mut catalog = Catalog::new(100);
    let members = [
        b"Alpha alpha bravo".as_slice(),
        b"bravo CHARLIE",
        "alpha Élan".as_bytes(),
        b"alpha \xff",
    ]
    .map(|payload| {
        catalog
            .record(SCOPE, payload.to_vec(), observe("source"))
            .unwrap()
    });
    catalog
        .record(SCOPE, b"out of manifest".to_vec(), observe("source"))
        .unwrap();
    catalog
        .record(
            OTHER_PROJECT,
            b"foreign project".to_vec(),
            observe("source"),
        )
        .unwrap();
    let manifest = members.each_ref().map(Digest::as_str);
    let revision = catalog.refresh_generation(SCOPE, None, &manifest).unwrap();

    assert!(matches!(
        catalog.index_active(SCOPE, 5),
        Err(GenerationError::Catalog(CatalogError::SizeLimit))
    ));
    assert!(matches!(
        catalog.index_active(OTHER_PROJECT, 6),
        Err(GenerationError::UnknownRevision)
    ));
    let index = catalog.index_active(SCOPE, 6).unwrap();
    assert_eq!(index.revision(), revision);
    // One returned match under the budget, while each eligible alternative
    // remains inspectable without changing the ranked answer.
    let first = index
        .inspect_page("alpha bravo", 1, 20, Some((None, 1)))
        .unwrap();
    let second = index
        .inspect_page(
            "alpha bravo",
            1,
            20,
            Some((first.next_candidate_after.map(Digest::as_str), 1)),
        )
        .unwrap();
    let last = index
        .inspect_page(
            "alpha bravo",
            1,
            20,
            Some((second.next_candidate_after.map(Digest::as_str), 1)),
        )
        .unwrap();
    assert_eq!(first.eligible_candidates, Some(3));
    assert_eq!(first.matches.len(), 1);
    let mut expected = [
        members[0].as_str(),
        members[1].as_str(),
        members[2].as_str(),
    ];
    expected.sort_unstable();
    assert_eq!(
        [&first, &second, &last].map(|p| p.candidates[0].evidence.digest().as_str()),
        expected
    );
    assert!(last.next_candidate_after.is_none());
    assert_eq!(first.matches[0].evidence.digest(), &members[0]);
    assert_eq!(second.matches, first.matches);
    assert_eq!(last.matches, first.matches);

    for query in [
        "ALPHA alpha bravo",
        "élan",
        "foreign",
        "manifest",
        "",
        "!",
        "missing",
    ] {
        for limit in [0, 1, 3] {
            for bytes in [0, 12, 20, 100] {
                let expected = catalog
                    .retrieve_active(SCOPE, query, limit, bytes)
                    .unwrap()
                    .1;
                assert_eq!(index.retrieve(query, limit, bytes).unwrap(), expected);
            }
        }
    }
    assert_eq!(
        index.retrieve(&"x".repeat(257), 0, 0),
        Err(CatalogError::InvalidQuery)
    );
}

#[test]
fn active_index_refuses_a_corrupt_member_even_before_querying() {
    let mut catalog = Catalog::new(100);
    let digest = catalog
        .record(SCOPE, b"example".to_vec(), observe("source"))
        .unwrap();
    catalog
        .refresh_generation(SCOPE, None, &[digest.as_str()])
        .unwrap();
    catalog
        .tenants
        .get_mut(SCOPE.tenant)
        .unwrap()
        .get_mut(SCOPE.project)
        .unwrap()
        .get_mut(digest.as_str())
        .unwrap()
        .payload
        .push(0);

    assert!(matches!(
        catalog.index_active(SCOPE, 2),
        Err(GenerationError::Catalog(CatalogError::Integrity))
    ));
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

#[test]
fn generation_changes_are_scoped_atomic_and_monotonic() {
    let mut catalog = Catalog::new(100);
    let first = catalog
        .record(SCOPE, b"first release".to_vec(), observe("first"))
        .unwrap();
    let second = catalog
        .record(SCOPE, b"second release".to_vec(), observe("second"))
        .unwrap();
    let outside = catalog
        .record(OTHER_PROJECT, b"other release".to_vec(), observe("other"))
        .unwrap();
    assert_eq!(
        catalog.retrieve_active(SCOPE, "release", 3, 100),
        Err(GenerationError::UnknownRevision)
    );
    let initial = catalog
        .refresh_generation(SCOPE, None, &[first.as_str()])
        .unwrap();
    assert_eq!(initial, 1);
    let (revision, matches) = catalog.retrieve_active(SCOPE, "release", 3, 100).unwrap();
    assert_eq!(revision, initial);
    assert_eq!(matches.len(), 1);
    assert_eq!(matches[0].evidence.digest(), &first);
    assert_eq!(catalog.active_revision(OTHER_PROJECT), Ok(None));

    assert_eq!(
        catalog.refresh_generation(SCOPE, Some(initial), &[first.as_str(), outside.as_str()]),
        Err(GenerationError::Catalog(CatalogError::Unavailable))
    );
    assert_eq!(
        catalog.refresh_generation(SCOPE, Some(initial), &[first.as_str(), first.as_str()]),
        Err(GenerationError::DuplicateDigest)
    );
    assert_eq!(catalog.active_revision(SCOPE), Ok(Some(initial)));

    let refreshed = catalog
        .refresh_generation(SCOPE, Some(initial), &[])
        .unwrap();
    assert_eq!(
        catalog.retrieve_active(SCOPE, "release", 3, 100),
        Ok((refreshed, vec![]))
    );
    let rolled_back = catalog
        .rollback_generation(SCOPE, refreshed, initial)
        .unwrap();
    assert_eq!(rolled_back, 3);
    assert_eq!(
        catalog.manifest(SCOPE, rolled_back),
        catalog.manifest(SCOPE, initial)
    );
    assert_eq!(
        catalog.refresh_generation(SCOPE, Some(initial), &[second.as_str()]),
        Err(GenerationError::StaleActiveRevision)
    );
    assert_eq!(
        catalog.retire_generation(SCOPE, rolled_back, rolled_back),
        Err(GenerationError::ActiveRevision)
    );
    catalog
        .retire_generation(SCOPE, rolled_back, initial)
        .unwrap();
    assert_eq!(
        catalog.rollback_generation(SCOPE, rolled_back, initial),
        Err(GenerationError::UnknownRevision)
    );
    assert_eq!(
        catalog
            .resolve_all(SCOPE, &[first.as_str(), second.as_str()])
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn corruption_blocks_generation_reads_and_rollback_atomically() {
    let mut catalog = Catalog::new(100);
    let old = catalog
        .record(SCOPE, b"old bytes".to_vec(), observe("old"))
        .unwrap();
    let first = catalog
        .refresh_generation(SCOPE, None, &[old.as_str()])
        .unwrap();
    let second = catalog.refresh_generation(SCOPE, Some(first), &[]).unwrap();
    catalog
        .tenants
        .get_mut(SCOPE.tenant)
        .unwrap()
        .get_mut(SCOPE.project)
        .unwrap()
        .get_mut(old.as_str())
        .unwrap()
        .payload
        .push(0);
    assert_eq!(
        catalog.rollback_generation(SCOPE, second, first),
        Err(GenerationError::Catalog(CatalogError::Integrity))
    );
    assert_eq!(
        catalog.retrieve_active(SCOPE, "old", 1, 100),
        Ok((second, vec![]))
    );
    let same_scope = catalog.refresh_generation(SCOPE, Some(second), &[old.as_str()]);
    assert_eq!(
        same_scope,
        Err(GenerationError::Catalog(CatalogError::Integrity))
    );

    let other = catalog
        .record(OTHER_PROJECT, b"outside".to_vec(), observe("other"))
        .unwrap();
    let other_revision = catalog
        .refresh_generation(OTHER_PROJECT, None, &[other.as_str()])
        .unwrap();
    catalog
        .tenants
        .get_mut(OTHER_PROJECT.tenant)
        .unwrap()
        .get_mut(OTHER_PROJECT.project)
        .unwrap()
        .get_mut(other.as_str())
        .unwrap()
        .payload
        .push(0);
    assert_eq!(
        catalog.retrieve_active(OTHER_PROJECT, "no matches", 0, 0),
        Err(GenerationError::Catalog(CatalogError::Integrity))
    );
    assert_eq!(
        catalog.active_revision(OTHER_PROJECT),
        Ok(Some(other_revision))
    );
}

#[test]
fn observation_document_binds_scoped_source_without_assigning_a_claim_verdict() {
    let mut catalog = Catalog::new(100);
    let observation = observe("source A");
    let digest = catalog
        .record(SCOPE, b"original".to_vec(), observe("source A"))
        .unwrap();
    let document = catalog
        .observation_document(SCOPE, digest.as_str(), &observation, "ev-1", "task-1")
        .unwrap();
    assert_eq!(
        document,
        writ_kernel::json::obj([
            ("contract_version", json::s("2.0")),
            ("tenant_id", json::s(SCOPE.tenant)),
            ("project_id", json::s(SCOPE.project)),
            ("evidence_id", json::s("ev-1")),
            ("task_id", json::s("task-1")),
            ("content_digest", json::s(digest.as_str())),
            ("source_ref", json::s("source A")),
            ("observed_at", json::s("1970-01-01T00:02:03Z")),
            ("claim_ids", json::Value::Arr(vec![])),
            ("verification_status", json::s("unverified")),
            ("stance", json::s("context")),
        ])
    );
    for (scope, source) in [(OTHER_PROJECT, &observation), (SCOPE, &observe("source B"))] {
        assert_eq!(
            catalog.observation_document(scope, digest.as_str(), source, "ev-1", "task-1"),
            Err(CatalogError::Unavailable)
        );
    }
    let late = || Observation {
        source_ref: "future".into(),
        observed_at_unix_secs: u64::MAX,
    };
    catalog.record(SCOPE, b"original".to_vec(), late()).unwrap();
    assert_eq!(
        catalog.observation_document(SCOPE, digest.as_str(), &late(), "ev-1", "task-1"),
        Err(CatalogError::InvalidObservation)
    );
}
