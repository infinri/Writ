use super::*;

const SCOPE: SessionScope<'_> = SessionScope {
    tenant: "tenant",
    project: "project",
};

fn binding(id: &str, generation: u32) -> SessionBinding<'_> {
    SessionBinding {
        scope: SCOPE,
        session: SessionRef { id, generation },
        principal: "owner",
        agent: "bound-agent",
    }
}

fn open<'a>(revision: u64, binding: SessionBinding<'a>, parent: Option<SessionRef<'a>>) -> Row<'a> {
    Row {
        revision,
        scope: SCOPE,
        transition: Transition::Open { binding, parent },
    }
}

fn close(revision: u64, session: SessionRef<'_>) -> Row<'_> {
    Row {
        revision,
        scope: SCOPE,
        transition: Transition::Close(session),
    }
}

#[test]
fn replay_preserves_exact_parent_generation_after_close_and_reissue() {
    let root = binding("session-a", 1);
    let child = binding("session-b", 1);
    let reissued = binding("session-a", 2);
    let rows = [
        open(1, root, None),
        open(2, child, Some(root.session)),
        close(3, root.session),
        open(4, reissued, None),
    ];
    let before = Snapshot::replay(SCOPE, 2, 4, rows[..2].iter().copied()).unwrap();
    let Delegation::Available(chain) = derive_delegation(child, &before) else {
        panic!("missing chain");
    };
    assert_eq!(chain.members()[0].binding, root);
    let after = Snapshot::replay(SCOPE, 4, 4, rows).unwrap();
    assert_eq!(derive_delegation(child, &after), Delegation::Unavailable);
    assert_eq!(derive_delegation(root, &after), Delegation::Unavailable);
    assert!(matches!(
        derive_delegation(reissued, &after),
        Delegation::Available(_)
    ));
    assert_eq!(
        Snapshot::replay(
            SCOPE,
            5,
            5,
            rows.into_iter()
                .chain([open(5, binding("session-c", 1), Some(child.session))])
        )
        .err(),
        Some(ReplayError::Parent)
    );
}

#[test]
fn replay_requires_an_exact_effective_scope_and_complete_ordered_prefix() {
    let root = binding("session-a", 1);
    let rows = [open(1, root, None), close(2, root.session)];
    for malformed in [
        vec![rows[0]],
        vec![rows[1], rows[0]],
        vec![rows[0], rows[0]],
    ] {
        assert_eq!(
            Snapshot::replay(SCOPE, 2, 2, malformed).err(),
            Some(ReplayError::Revision)
        );
    }
    assert_eq!(
        Snapshot::replay(SCOPE, 1, 2, rows).err(),
        Some(ReplayError::Revision)
    );
    assert_eq!(
        Snapshot::replay(SCOPE, 2, 1, rows).err(),
        Some(ReplayError::Capacity)
    );
    let other_scope = SessionScope {
        tenant: "other",
        ..SCOPE
    };
    assert_eq!(
        Snapshot::replay(
            SCOPE,
            1,
            1,
            [Row {
                scope: other_scope,
                ..rows[0]
            }]
        )
        .err(),
        Some(ReplayError::Scope)
    );
}

#[test]
fn replay_refuses_rebinding_or_closing_the_wrong_generation() {
    let root = binding("session-a", 1);
    let reissued = binding("session-a", 2);
    for malformed in [
        [open(1, root, None), open(2, reissued, None)],
        [open(1, root, None), close(2, reissued.session)],
        [
            open(1, binding("session-a", 0), None),
            close(2, reissued.session),
        ],
    ] {
        assert_eq!(
            Snapshot::replay(SCOPE, 2, 2, malformed).err(),
            Some(ReplayError::Transition)
        );
    }
}

#[test]
fn replay_checks_existing_parent_and_depth_before_admission() {
    let labels: Vec<_> = (0..=MAX_MEMBERS).map(|i| format!("session-{i}")).collect();
    let rows: Vec<_> = labels
        .iter()
        .enumerate()
        .map(|(i, label)| {
            open(
                (i + 1) as u64,
                binding(label, 1),
                i.checked_sub(1)
                    .map(|parent| binding(&labels[parent], 1).session),
            )
        })
        .collect();
    let max = MAX_MEMBERS as u64;
    assert!(Snapshot::replay(SCOPE, max, max + 1, rows.iter().take(MAX_MEMBERS).copied()).is_ok());
    assert_eq!(
        Snapshot::replay(SCOPE, max + 1, max + 1, rows).err(),
        Some(ReplayError::Parent)
    );
}
