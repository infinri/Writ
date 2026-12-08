#![allow(clippy::unwrap_used)]
use rusqlite::Connection;
use writ_kernel::json::Digest;
use writ_policy_management_lab::{
    identity::{CatalogAuthority, CATALOG_SCHEMA},
    Authenticator,
};

#[test]
fn credential_rotation_revocation_expiry_scope_and_pin_order() {
    let lab = std::env::temp_dir().join(format!("writ-m6-catalog-{}", std::process::id()));
    std::fs::create_dir(&lab).unwrap();
    let path = lab.join("identity.db");
    let db = Connection::open(&path).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    db.execute_batch(
        "INSERT INTO principals VALUES('alice','management',1);
        INSERT INTO scoped_grants VALUES('alice','team','project','viewer');",
    )
    .unwrap();
    let token = b"01234567890123456789012345678901";
    let next = b"12345678901234567890123456789012";
    let issue = |credential: &[u8], expiry: i64| {
        db.execute(
            "INSERT INTO credentials VALUES(?,'alice',0,?,0)",
            rusqlite::params![Digest::of_bytes(credential).as_str(), expiry],
        )
        .unwrap();
    };
    issue(token, 4102444800);
    let owner = CatalogAuthority(path);
    assert!(owner.authenticate(b"fixture-viewer").is_none());
    let guard = owner.pin(token).unwrap();
    assert_eq!(guard.principal().grants[0].scope.tenant, "team");
    db.busy_timeout(std::time::Duration::ZERO).unwrap();
    assert!(db.execute("UPDATE credentials SET revoked=1", []).is_err());
    drop(guard);
    db.execute_batch("BEGIN; UPDATE credentials SET revoked=1;")
        .unwrap();
    issue(next, 4102444800);
    db.execute_batch("COMMIT").unwrap();
    assert!(owner.authenticate(token).is_none());
    assert!(owner.authenticate(next).is_some());
    db.execute("DELETE FROM scoped_grants", []).unwrap();
    assert!(owner.authenticate(next).unwrap().grants.is_empty());
    db.execute("UPDATE principals SET active=0", []).unwrap();
    assert!(owner.authenticate(next).is_none());
    db.execute("UPDATE principals SET active=1", []).unwrap();
    let expired = b"22222222222222222222222222222222";
    issue(expired, 1);
    assert!(owner.authenticate(expired).is_none());
    db.execute_batch("PRAGMA journal_mode=WAL").unwrap();
    assert!(owner.authenticate(next).is_none());
    assert_eq!(
        db.query_row(
            "SELECT count(*) FROM credential_audit WHERE change='credential.revoked'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
    drop(db);
    std::fs::remove_dir_all(lab).unwrap();
}

#[test]
fn existing_catalog_reads_survive_additive_steward_grant_installation() {
    use writ_policy_management_lab::{identity::MEMORY_STEWARD_SCHEMA, Role};
    let root = std::env::temp_dir().join(format!("writ-legacy-steward-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let path = root.join("identity.db");
    let db = Connection::open(&path).unwrap();
    db.execute_batch(include_str!("../src/identity.sql"))
        .unwrap();
    db.execute_batch(
        "INSERT INTO principals VALUES('alice','management',1);
        INSERT INTO scoped_grants VALUES('alice','a','p','viewer');",
    )
    .unwrap();
    let token = b"unique-credential-for-legacy-steward";
    db.execute(
        "INSERT INTO credentials VALUES(?,'alice',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();
    let authority = CatalogAuthority(path);
    let old = authority.authenticate(token).unwrap();
    assert_eq!(old.grants.len(), 1);
    assert_eq!(old.grants[0].role, Role::Viewer);
    db.execute_batch(MEMORY_STEWARD_SCHEMA).unwrap();
    assert_eq!(authority.authenticate(token).unwrap(), old);
    db.execute("INSERT INTO memory_stewards VALUES('alice','a','p')", [])
        .unwrap();
    let guard = authority.pin(token).unwrap();
    assert!(guard
        .principal()
        .grants
        .iter()
        .any(|grant| grant.role == Role::MemorySteward));
    db.busy_timeout(std::time::Duration::ZERO).unwrap();
    assert!(db.execute("DELETE FROM memory_stewards", []).is_err());
    drop(guard);
    db.execute("DELETE FROM memory_stewards", []).unwrap();
    assert_eq!(authority.authenticate(token).unwrap(), old);
    assert_eq!(
        db.query_row(
            "SELECT count(*) FROM credential_audit WHERE role='memory-steward'",
            [],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    drop(db);
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn retained_access_review_head_survives_owner_retry_and_catalog_upgrade() {
    use writ_policy_management_lab::identity::AUDIT_ORDER_SCHEMA;
    let mut db = Connection::open_in_memory().unwrap();
    db.execute_batch(include_str!("../src/identity.sql"))
        .unwrap();
    db.execute_batch(
        "INSERT INTO principals VALUES ('reviewer','management',1);
        INSERT INTO credential_audit(seq,happened,change,subject,tenant,project,role)
        VALUES(4,100,'grant.added','reviewer','a','p','viewer')",
    )
    .unwrap();
    let tx = db.transaction().unwrap();
    tx.execute_batch(AUDIT_ORDER_SCHEMA).unwrap();
    tx.commit().unwrap();

    for sequence in [4_i64, 2, 0, -1] {
        assert!(db
            .execute(
                "INSERT OR REPLACE INTO credential_audit(seq,happened,change,subject)
             VALUES(?1,200,'principal.status','other')",
                [sequence],
            )
            .is_err());
    }
    db.execute(
        "INSERT INTO scoped_grants VALUES ('reviewer','a','p','security-auditor')",
        [],
    )
    .unwrap();
    let mut query = db
        .prepare("SELECT seq,change FROM credential_audit ORDER BY seq")
        .unwrap();
    let rows: Vec<(i64, String)> = query
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))
        .unwrap()
        .collect::<rusqlite::Result<_>>()
        .unwrap();
    assert_eq!(
        rows,
        vec![
            (1, "principal.created".into()),
            (4, "grant.added".into()),
            (5, "grant.added".into())
        ]
    );
}
