use super::*;

const SCOPE: SessionScope<'_> = SessionScope {
    tenant: "tenant",
    project: "project",
};
const LEAF: SessionBinding<'_> = SessionBinding {
    scope: SCOPE,
    session: session("leaf"),
    principal: "leaf-principal",
    agent: "leaf-agent",
};

const fn session(id: &str) -> SessionRef<'_> {
    SessionRef { id, generation: 1 }
}

fn records() -> [SessionRecord<'static>; 3] {
    [
        make_record("root", None),
        make_record("child", Some("root")),
        SessionRecord {
            binding: LEAF,
            parent: Some(session("child")),
            active: true,
        },
    ]
}

fn make_record<'a>(id: &'a str, parent: Option<&'a str>) -> SessionRecord<'a> {
    SessionRecord {
        binding: SessionBinding {
            scope: SCOPE,
            session: session(id),
            principal: "ancestor-principal",
            agent: "ancestor-agent",
        },
        parent: parent.map(session),
        active: true,
    }
}

struct Rows<'a>(&'a [SessionRecord<'a>]);

impl SessionSnapshot for Rows<'_> {
    fn lookup(&self, session: &str) -> Option<SessionRecord<'_>> {
        let mut matches = self
            .0
            .iter()
            .filter(|row| row.binding.session.id == session);
        let record = matches.next()?;
        matches.next().is_none().then_some(*record)
    }
}

fn fingerprint(rows: &[SessionRecord<'_>]) -> String {
    let snapshot = Rows(rows);
    let Delegation::Available(chain) = derive_delegation(LEAF, &snapshot) else {
        panic!("expected complete chain");
    };
    chain.fingerprint().as_str().into()
}

#[test]
fn member_order_follows_trusted_parent_links() {
    let mut rows = records();
    rows.swap(0, 2);
    let snapshot = Rows(&rows);
    let Delegation::Available(chain) = derive_delegation(LEAF, &snapshot) else {
        panic!("expected complete chain");
    };
    let ids: Vec<_> = chain
        .members()
        .iter()
        .map(|row| row.binding.session.id)
        .collect();
    assert_eq!(ids, ["root", "child", "leaf"]);
    assert_eq!(chain.fingerprint().as_str(), fingerprint(&records()));
}

#[test]
fn lineage_changes_invalidate_prior_fingerprint() {
    let original = records();
    let expected = fingerprint(&original);
    let snapshot = Rows(&original);
    let Delegation::Available(chain) = derive_delegation(LEAF, &snapshot) else {
        panic!("expected complete chain");
    };
    assert!(matches!(
        verify_delegation(LEAF, &snapshot, chain.fingerprint()),
        Delegation::Available(_)
    ));

    let mut rows = original;
    rows[2].parent = Some(session("root"));
    assert_ne!(fingerprint(&rows), expected);
    assert_eq!(
        verify_delegation(LEAF, &Rows(&rows), chain.fingerprint()),
        Delegation::Unavailable
    );

    let mut rows = original;
    rows[2].parent = Some(session("root"));
    rows[0].parent = Some(session("child"));
    rows[1].parent = None;
    assert_ne!(fingerprint(&rows), expected);
    assert_eq!(
        verify_delegation(LEAF, &Rows(&rows), chain.fingerprint()),
        Delegation::Unavailable
    );

    let mut rows = original;
    rows[0].binding.agent = "another-agent";
    assert_ne!(fingerprint(&rows), expected);
    assert_eq!(
        verify_delegation(LEAF, &Rows(&rows), chain.fingerprint()),
        Delegation::Unavailable
    );
}

#[test]
fn connection_and_parent_links_refuse_reissued_sessions() {
    let mut rows = records();
    rows[2].binding.session.generation += 1;
    assert_eq!(
        derive_delegation(LEAF, &Rows(&rows)),
        Delegation::Unavailable
    );
    let readmitted = rows[2].binding;
    assert!(matches!(
        derive_delegation(readmitted, &Rows(&rows)),
        Delegation::Available(_)
    ));

    rows[0].binding.session.generation += 1;
    assert_eq!(
        derive_delegation(readmitted, &Rows(&rows)),
        Delegation::Unavailable
    );
    rows[1].binding.session.generation += 1;
    rows[1].parent = Some(rows[0].binding.session);
    rows[2].binding.session.generation += 1;
    rows[2].parent = Some(rows[1].binding.session);
    let replacement = rows[2].binding;
    assert!(matches!(
        derive_delegation(replacement, &Rows(&rows)),
        Delegation::Available(_)
    ));

    rows[0].binding.session.generation = 0;
    rows[1].parent = Some(rows[0].binding.session);
    assert_eq!(
        derive_delegation(replacement, &Rows(&rows)),
        Delegation::Unavailable
    );
}

#[test]
fn absent_ambiguous_inactive_cross_scope_and_cyclic_lineages_are_unavailable() {
    let original = records();
    let duplicate = [original[0], original[0], original[1], original[2]];
    let mut revoked = original;
    revoked[1].active = false;
    let mut cross_scope = original;
    cross_scope[1].binding.scope.project = "different";
    let mut cyclic = original;
    cyclic[0].parent = Some(session("child"));
    for rows in [&original[1..], &duplicate, &revoked, &cross_scope, &cyclic] {
        assert_eq!(
            derive_delegation(LEAF, &Rows(rows)),
            Delegation::Unavailable
        );
    }

    let different_connection = SessionBinding {
        agent: "another-agent",
        ..LEAF
    };
    assert_eq!(
        derive_delegation(different_connection, &Rows(&original)),
        Delegation::Unavailable
    );
}

#[test]
fn refuses_chain_beyond_bound() {
    let ids: Vec<_> = (0..MAX_MEMBERS).map(|i| format!("session-{i}")).collect();
    let mut rows: Vec<_> = ids
        .iter()
        .enumerate()
        .map(|(i, id)| make_record(id, i.checked_sub(1).map(|j| ids[j].as_str())))
        .collect();
    rows.push(SessionRecord {
        binding: LEAF,
        parent: ids.last().map(|id| session(id)),
        active: true,
    });
    assert_eq!(
        derive_delegation(LEAF, &Rows(&rows)),
        Delegation::Unavailable
    );
    rows[1].parent = None;
    assert!(matches!(
        derive_delegation(LEAF, &Rows(&rows)),
        Delegation::Available(_)
    ));
}
