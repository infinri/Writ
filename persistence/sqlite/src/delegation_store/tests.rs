use super::*;
use crate::delegation::{derive_delegation, Delegation, SessionSnapshot};

const SCOPE: SessionScope<'static> = SessionScope {
    tenant: "tenant",
    project: "project",
};

fn binding(id: &'static str, generation: u32) -> SessionBinding<'static> {
    SessionBinding {
        scope: SCOPE,
        session: SessionRef { id, generation },
        principal: "operator",
        agent: "agent",
    }
}

fn open<'a>(binding: SessionBinding<'a>, parent: Option<SessionRef<'a>>) -> Transition<'a> {
    Transition::Open { binding, parent }
}

#[test]
fn durable_generation_and_scope_survive_reopen() {
    let path = std::env::temp_dir().join(format!("writ-delegation-log-{}", std::process::id()));
    std::fs::File::create_new(&path).unwrap();
    let parent = binding("root", 1);
    let child = binding("child", 1);
    {
        let mut db = Connection::open(&path).unwrap();
        initialize(&mut db).unwrap();
        assert_eq!(append(&mut db, SCOPE, 0, open(parent, None)).unwrap(), 1);
        assert_eq!(
            append(&mut db, SCOPE, 1, open(child, Some(parent.session))).unwrap(),
            2
        );
    }
    let mut db = Connection::open(&path).unwrap();
    assert!(inspect(&mut db, SCOPE, |revision, snapshot| {
        revision == 2 && matches!(derive_delegation(child, snapshot), Delegation::Available(_))
    })
    .unwrap());
    assert!(matches!(
        append(&mut db, SCOPE, 1, Transition::Close(parent.session)),
        Err(StoreError::RevisionConflict { current: 2 })
    ));
    assert_eq!(
        append(&mut db, SCOPE, 2, Transition::Close(parent.session)).unwrap(),
        3
    );
    assert_eq!(
        append(&mut db, SCOPE, 3, open(binding("root", 2), None)).unwrap(),
        4
    );
    assert!(inspect(&mut db, SCOPE, |_, snapshot| {
        matches!(derive_delegation(child, snapshot), Delegation::Unavailable)
    })
    .unwrap());
    let other = SessionScope {
        project: "other",
        ..SCOPE
    };
    assert!(inspect(&mut db, other, |revision, snapshot| {
        revision == 0 && snapshot.lookup("child").is_none()
    })
    .unwrap());
    drop(db);
    std::fs::remove_file(path).unwrap();
}

#[test]
fn invalid_transition_and_partial_writes_leave_no_new_revision() {
    let mut db = Connection::open_in_memory().unwrap();
    initialize(&mut db).unwrap();
    let parent = binding("root", 1);
    let child = binding("child", 1);
    assert_eq!(append(&mut db, SCOPE, 0, open(parent, None)).unwrap(), 1);
    let wrong = binding("root", 2);
    assert!(matches!(
        append(&mut db, SCOPE, 1, open(child, Some(wrong.session))),
        Err(StoreError::Replay(ReplayError::Parent))
    ));
    db.execute_batch(
        "CREATE TRIGGER test_refusal BEFORE UPDATE ON delegation_scopes
         BEGIN SELECT RAISE(ABORT, 'test failure'); END;",
    )
    .unwrap();
    let error = append(&mut db, SCOPE, 1, open(child, Some(parent.session))).unwrap_err();
    assert_eq!(error.code(), Some(rusqlite::ErrorCode::ConstraintViolation));
    assert!(inspect(&mut db, SCOPE, |revision, snapshot| {
        revision == 1 && snapshot.lookup("child").is_none()
    })
    .unwrap());

    db.execute("DELETE FROM delegation_events", []).unwrap();
    assert!(matches!(
        inspect(&mut db, SCOPE, |_, _| panic!("view exposed after deletion")),
        Err(StoreError::Replay(ReplayError::Revision))
    ));
    db.execute(
        "INSERT INTO delegation_events (tenant, project, revision, session, generation)
         VALUES (?1, ?2, 2, 'orphan', 1)",
        params![SCOPE.tenant, SCOPE.project],
    )
    .unwrap();
    assert!(matches!(
        inspect(&mut db, SCOPE, |_, _| panic!(
            "view exposed after revision substitution"
        )),
        Err(StoreError::Replay(ReplayError::Revision))
    ));
}

#[test]
fn lifecycle_write_and_workflow_fact_share_the_outer_commit() {
    let mut db = Connection::open_in_memory().unwrap();
    initialize(&mut db).unwrap();
    db.execute("CREATE TABLE workflow (revision INTEGER PRIMARY KEY)", [])
        .unwrap();
    let root = binding("root", 1);
    for commit in [false, true] {
        let mut tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .unwrap();
        let revision = append_in_transaction(&mut tx, SCOPE, 0, open(root, None)).unwrap();
        tx.execute(
            "INSERT INTO workflow VALUES (?1)",
            [u32::try_from(revision).unwrap()],
        )
        .unwrap();
        if commit {
            tx.commit().unwrap();
        } else {
            tx.rollback().unwrap();
        }
        let count: u32 = db
            .query_row("SELECT count(*) FROM workflow", [], |row| row.get(0))
            .unwrap();
        assert_eq!(count, u32::from(commit));
        assert_eq!(
            inspect(&mut db, SCOPE, |through, _| through).unwrap(),
            u64::from(count)
        );
    }

    db.execute_batch(
        "CREATE TEMP TRIGGER refuse_mark BEFORE UPDATE ON delegation_scopes
                      BEGIN SELECT RAISE(ABORT, 'fixture refusal'); END;",
    )
    .unwrap();
    let mut tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .unwrap();
    assert!(append_in_transaction(&mut tx, SCOPE, 1, Transition::Close(root.session)).is_err());
    tx.commit().unwrap();
    assert!(inspect(&mut db, SCOPE, |revision, snapshot| revision == 1
        && snapshot.lookup("root").unwrap().active)
    .unwrap());
}

#[test]
fn concurrent_connections_cannot_append_at_the_same_revision() {
    use std::sync::{Arc, Barrier};
    use std::thread;

    let path = std::env::temp_dir().join(format!(
        "writ-concurrent-delegation-log-{}",
        std::process::id()
    ));
    std::fs::File::create_new(&path).unwrap();
    let mut readback = Connection::open(&path).unwrap();
    initialize(&mut readback).unwrap();
    let ready = Arc::new(Barrier::new(2));
    let submit = |name| {
        let ready = Arc::clone(&ready);
        let mut db = Connection::open(&path).unwrap();
        thread::spawn(move || {
            ready.wait();
            append(&mut db, SCOPE, 0, open(binding(name, 1), None))
        })
    };
    let one = submit("one");
    let two = submit("two");
    let results = [one.join().unwrap(), two.join().unwrap()];
    assert_eq!(
        results.iter().filter(|call| matches!(call, Ok(1))).count(),
        1
    );
    assert_eq!(
        results
            .iter()
            .filter(|call| matches!(call, Err(StoreError::RevisionConflict { current: 1 })))
            .count(),
        1
    );
    assert!(inspect(&mut readback, SCOPE, |revision, snapshot| {
        revision == 1 && (snapshot.lookup("one").is_some() ^ snapshot.lookup("two").is_some())
    })
    .unwrap());
    drop(readback);
    std::fs::remove_file(path).unwrap();
}

#[test]
fn reconcile_compares_exact_revision_even_after_later_transitions() {
    let mut db = Connection::open_in_memory().unwrap();
    initialize(&mut db).unwrap();
    let root = binding("root", 1);
    let opened = open(root, None);
    assert_eq!(
        reconcile(&mut db, SCOPE, 1, opened).unwrap(),
        Reconciliation::Absent
    );
    assert_eq!(append(&mut db, SCOPE, 0, opened).unwrap(), 1);
    assert_eq!(
        append(&mut db, SCOPE, 1, Transition::Close(root.session)).unwrap(),
        2
    );
    assert_eq!(
        append(&mut db, SCOPE, 2, open(binding("root", 2), None)).unwrap(),
        3
    );

    assert_eq!(
        reconcile(&mut db, SCOPE, 1, opened).unwrap(),
        Reconciliation::Match
    );
    assert_eq!(
        reconcile(&mut db, SCOPE, 1, open(binding("competing", 1), None)).unwrap(),
        Reconciliation::Conflict,
    );
    assert_eq!(
        reconcile(&mut db, SCOPE, 2, Transition::Close(root.session)).unwrap(),
        Reconciliation::Match,
    );
    assert_eq!(
        reconcile(&mut db, SCOPE, 4, opened).unwrap(),
        Reconciliation::Absent
    );
    let other = SessionScope {
        project: "other",
        ..SCOPE
    };
    assert_eq!(
        reconcile(
            &mut db,
            other,
            1,
            open(
                SessionBinding {
                    scope: other,
                    ..root
                },
                None
            )
        )
        .unwrap(),
        Reconciliation::Absent,
    );
    assert!(matches!(
        reconcile(&mut db, SCOPE, 0, opened),
        Err(StoreError::Replay(ReplayError::Revision)),
    ));

    db.execute("DELETE FROM delegation_events WHERE revision = 3", [])
        .unwrap();
    assert!(matches!(
        reconcile(&mut db, SCOPE, 1, opened),
        Err(StoreError::Replay(ReplayError::Revision)),
    ));
}

#[test]
fn import_preserves_exact_lineage_and_recovers_after_later_updates() {
    let mut db = Connection::open_in_memory().unwrap();
    initialize(&mut db).unwrap();
    let root = binding("root", 3);
    let child = binding("child", 1);
    let rows = [
        Row {
            revision: 1,
            scope: SCOPE,
            transition: open(root, None),
        },
        Row {
            revision: 2,
            scope: SCOPE,
            transition: open(child, Some(root.session)),
        },
    ];

    assert_eq!(
        import_history(&mut db, SCOPE, 2, &rows).unwrap(),
        Import::Applied
    );
    assert!(inspect(&mut db, SCOPE, |revision, snapshot| {
        revision == 2 && matches!(derive_delegation(child, snapshot), Delegation::Available(_))
    })
    .unwrap());
    append(&mut db, SCOPE, 2, Transition::Close(root.session)).unwrap();
    assert_eq!(
        import_history(&mut db, SCOPE, 2, &rows).unwrap(),
        Import::AlreadyPresent
    );
    assert!(inspect(&mut db, SCOPE, |revision, snapshot| {
        revision == 3 && matches!(derive_delegation(child, snapshot), Delegation::Unavailable)
    })
    .unwrap());

    let competing = [Row {
        transition: open(binding("substitute", 3), None),
        ..rows[0]
    }];
    assert!(matches!(
        import_history(&mut db, SCOPE, 1, &competing),
        Err(StoreError::RevisionConflict { current: 3 })
    ));
}

#[test]
fn import_validates_transitions_and_rolls_back_a_mid_batch_failure() {
    let mut db = Connection::open_in_memory().unwrap();
    initialize(&mut db).unwrap();
    let parent = binding("root", 1);
    let mut rows = [
        Row {
            revision: 1,
            scope: SCOPE,
            transition: open(parent, None),
        },
        Row {
            revision: 2,
            scope: SCOPE,
            transition: open(binding("child", 1), Some(binding("root", 2).session)),
        },
    ];
    assert!(matches!(
        import_history(&mut db, SCOPE, 2, &rows),
        Err(StoreError::Replay(ReplayError::Parent))
    ));
    rows[1].transition = open(binding("child", 1), Some(parent.session));
    db.execute_batch(
        "CREATE TRIGGER test_import_refusal BEFORE INSERT ON delegation_events
         WHEN NEW.revision = 2 BEGIN SELECT RAISE(ABORT, 'test failure'); END;",
    )
    .unwrap();
    assert!(import_history(&mut db, SCOPE, 2, &rows).is_err());
    assert_eq!(inspect(&mut db, SCOPE, |revision, _| revision).unwrap(), 0);
    db.execute_batch("DROP TRIGGER test_import_refusal")
        .unwrap();
    assert_eq!(
        import_history(&mut db, SCOPE, 2, &rows).unwrap(),
        Import::Applied
    );
}

#[test]
fn recover_scope_replays_a_pinned_backup_and_preserves_later_destination_events() {
    let mut source = Connection::open_in_memory().unwrap();
    let mut destination = Connection::open_in_memory().unwrap();
    initialize(&mut source).unwrap();
    initialize(&mut destination).unwrap();
    let parent = binding("root", 3);
    let child = binding("child", 1);
    append(&mut source, SCOPE, 0, open(parent, None)).unwrap();
    append(&mut source, SCOPE, 1, open(child, Some(parent.session))).unwrap();
    source.execute_batch("PRAGMA query_only=ON").unwrap();

    assert!(matches!(
        recover_scope(&mut source, &mut destination, SCOPE, 1),
        Err(StoreError::RevisionConflict { current: 2 })
    ));
    for table in ["delegation_events", "delegation_scopes"] {
        destination
            .execute_batch(&format!(
                "CREATE TEMP TRIGGER ignore_write BEFORE INSERT ON {table}
             BEGIN SELECT RAISE(IGNORE); END;"
            ))
            .unwrap();
        assert!(matches!(
            recover_scope(&mut source, &mut destination, SCOPE, 2),
            Err(StoreError::InvalidRow)
        ));
        assert_eq!(inspect(&mut destination, SCOPE, |rev, _| rev).unwrap(), 0);
        destination
            .execute_batch("DROP TRIGGER ignore_write")
            .unwrap();
    }

    assert_eq!(
        recover_scope(&mut source, &mut destination, SCOPE, 2).unwrap(),
        Import::Applied
    );
    assert!(inspect(&mut destination, SCOPE, |rev, snapshot| rev == 2
        && matches!(
            derive_delegation(child, snapshot),
            Delegation::Available(_)
        ))
    .unwrap());
    append(
        &mut destination,
        SCOPE,
        2,
        Transition::Close(parent.session),
    )
    .unwrap();
    assert_eq!(
        recover_scope(&mut source, &mut destination, SCOPE, 2).unwrap(),
        Import::AlreadyPresent
    );
    assert!(inspect(&mut destination, SCOPE, |rev, snapshot| rev == 3
        && matches!(derive_delegation(child, snapshot), Delegation::Unavailable))
    .unwrap());

    source
        .execute_batch("PRAGMA query_only=OFF; DELETE FROM delegation_events WHERE revision=1")
        .unwrap();
    assert!(matches!(
        recover_scope(&mut source, &mut destination, SCOPE, 2),
        Err(StoreError::Replay(ReplayError::Revision))
    ));
}

#[test]
fn append_and_recovery_roll_back_side_effects_that_substitute_an_earlier_binding() {
    let mut source = Connection::open_in_memory().unwrap();
    let mut destination = Connection::open_in_memory().unwrap();
    initialize(&mut source).unwrap();
    initialize(&mut destination).unwrap();
    let parent = binding("root", 1);
    let child = binding("child", 1);
    let substitute = "CREATE TEMP TRIGGER substitute AFTER INSERT ON delegation_events
           WHEN NEW.revision = 2 BEGIN
               UPDATE delegation_events SET principal='other'
               WHERE tenant=NEW.tenant AND project=NEW.project AND revision=1;
           END;";
    append(&mut source, SCOPE, 0, open(parent, None)).unwrap();
    source.execute_batch(substitute).unwrap();
    assert!(matches!(
        append(&mut source, SCOPE, 1, open(child, Some(parent.session))),
        Err(StoreError::InvalidRow)
    ));
    assert!(inspect(&mut source, SCOPE, |rev, snapshot| rev == 1
        && snapshot.lookup("root").unwrap().binding == parent)
    .unwrap());
    source.execute_batch("DROP TRIGGER substitute").unwrap();
    append(&mut source, SCOPE, 1, open(child, Some(parent.session))).unwrap();
    destination.execute_batch(substitute).unwrap();
    assert!(matches!(
        recover_scope(&mut source, &mut destination, SCOPE, 2),
        Err(StoreError::InvalidRow)
    ));
    assert_eq!(inspect(&mut destination, SCOPE, |rev, _| rev).unwrap(), 0);
}
