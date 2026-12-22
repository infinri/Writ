//! Real SQLite transactions and two independent, scoped ingress keys.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use rusqlite::Connection;
use writ_broker::human::SubjectId;
use writ_broker::ingress::{verify_ingress_keyed, IngressBindings, Seal};
use writ_broker::keys::{
    IngressKey, KeyId, KeyPurpose, KeyValidity, Material, MaterialDigest, MemoryKeySource,
};
use writ_broker::writ_kernel::json::{self, s, Digest, Value};
use writ_broker::writ_kernel::time::Timestamp;
use writ_ledger_sqlite::delegation::lifecycle::{Row, Transition};
use writ_ledger_sqlite::delegation::{
    derive_delegation, Delegation, SessionBinding, SessionRef, SessionScope,
};
use writ_ledger_sqlite::delegation_authority::{Authority, Evidence, Head, Preparation, Verifier};
use writ_ledger_sqlite::delegation_store::{inspect, StoreError};

const SCOPE: SessionScope<'static> = SessionScope {
    tenant: "t",
    project: "p",
};
const ISSUER: &str = "lifecycle";
const REALM: &str = "adapter";

fn session(
    id: &'static str,
    principal: &'static str,
    agent: &'static str,
) -> SessionBinding<'static> {
    SessionBinding {
        scope: SCOPE,
        session: SessionRef { id, generation: 1 },
        principal,
        agent,
    }
}

fn sign(value: &Value, issuer: &str, key: &KeyId, byte: u8) -> Value {
    Seal::create_keyed(
        value,
        issuer,
        key,
        &IngressKey::from_bytes(vec![byte; 32]).unwrap(),
    )
    .unwrap()
    .to_value()
}

fn add_reviewer(db: &Connection, s: &SubjectId) {
    db.execute("INSERT INTO subjects (issuer,subject,kind,created_at) VALUES (?1,?2,'human','2026-12-08T00:00:00Z')",
        (&s.issuer,&s.subject)).unwrap();
    db.execute("INSERT INTO enrollments (issuer, subject, enrolled_at,enrolled_by_issuer,enrolled_by) VALUES (?1,?2,'2026-12-08T00:00:00Z','humans','admin')",(&s.issuer,&s.subject)).unwrap();
}

fn now() -> Timestamp {
    Timestamp::parse_rfc3339("2026-12-08T00:00:00Z").unwrap()
}

fn source(issuer: &KeyId, adapter: &KeyId) -> MemoryKeySource {
    let mut keys = MemoryKeySource::new(60);
    for (key, byte) in [(issuer, 1), (adapter, 2)] {
        keys.insert(
            key.clone(),
            Material::new(KeyPurpose::Ingress, vec![byte; 32]).unwrap(),
            KeyValidity::new(now().plus_seconds(-3600), now().plus_seconds(3600)).unwrap(),
        );
    }
    keys
}

fn request(leaf: SessionBinding<'_>, parent: Option<&str>) -> Value {
    json::obj([
        ("contract_version", s("2.0")),
        ("request_id", s("req")),
        ("trace_id", s("trace")),
        ("tenant_id", s("t")),
        ("project_id", s("p")),
        ("session_id", s(leaf.session.id)),
        ("agent_id", s(leaf.agent)),
        ("parent_session_id", parent.map_or(Value::Null, s)),
        ("idempotency_key", s("exact-key")),
        (
            "principal",
            json::obj([
                ("id", s(leaf.principal)),
                ("verified_by", s(REALM)),
                ("authn_method", s("os_peer_credential")),
            ]),
        ),
        (
            "action",
            json::obj([
                ("kind", s("file.write")),
                (
                    "resource",
                    json::obj([
                        ("uri", s("file:t/p/review/a")),
                        ("canonical_resource_id", s("file:t/p/review/a")),
                    ]),
                ),
                ("action_digest", s(Digest::of_bytes(b"write").as_str())),
            ]),
        ),
    ])
}

fn append(
    db: &mut Connection,
    auth: &Authority<'_>,
    v: &Verifier<'_>,
    prior: &Head,
    transition: Transition<'_>,
) -> Head {
    let row = Row {
        scope: SCOPE,
        revision: prior.revision + 1,
        transition,
    };
    let expected = Head {
        revision: row.revision,
        history: auth.next_history(prior, row).unwrap(),
    };
    let doc = auth.head_document(&expected).unwrap();
    let mut tx = db.transaction().unwrap();
    // A host ingress key cannot create lifecycle generations.
    assert!(matches!(
        auth.append(
            &mut tx,
            v,
            prior,
            row,
            &sign(&doc, REALM, auth.ingress_key, 2)
        ),
        Err(StoreError::Authority)
    ));
    let head = auth
        .append(&mut tx, v, prior, row, &sign(&doc, ISSUER, auth.key, 1))
        .unwrap();
    tx.commit().unwrap();
    head
}

fn proof(
    db: &mut Connection,
    auth: &Authority<'_>,
    v: &Verifier<'_>,
    request: &Value,
    connection: SessionBinding<'_>,
) -> (Value, Value, Value) {
    let (members, chain_digest) = inspect(db, SCOPE, |_, snapshot| {
        let Delegation::Available(chain) = derive_delegation(connection, snapshot) else {
            panic!("missing chain")
        };
        (chain.encoded_members(), chain.fingerprint().clone())
    })
    .unwrap();
    let envelope = auth
        .ingress_document(request, connection, &members)
        .unwrap();
    let seal = sign(&envelope, REALM, auth.ingress_key, 2);
    let mut bindings = IngressBindings::new();
    bindings.bind(REALM, auth.ingress_key.clone());
    assert!(verify_ingress_keyed(request, Some(&seal), v.keys, &bindings, v.now).is_err());
    // Even a valid J-3 MAC over a bare ActionRequest cannot confer delegation.
    for member in ["agent_id", "parent_session_id"] {
        let mut raw = request.as_obj().unwrap().clone();
        raw.insert("agent_id".into(), Value::Null);
        raw.insert("parent_session_id".into(), Value::Null);
        raw.insert(member.into(), s("asserted"));
        let raw = Value::Obj(raw);
        let bare_seal = sign(&raw, REALM, auth.ingress_key, 2);
        assert!(verify_ingress_keyed(&raw, Some(&bare_seal), v.keys, &bindings, v.now).is_err());
    }
    let verified = verify_ingress_keyed(&envelope, Some(&seal), v.keys, &bindings, v.now).unwrap();
    let doc = auth.request_document(&verified, &chain_digest).unwrap();
    (seal, sign(&doc, ISSUER, auth.key, 1), members)
}

#[test]
fn issuer_verified_history_separates_all_members_and_fences_changed_requests_and_reissued_sessions()
{
    let writer = KeyId::parse("ingress/writer").unwrap();
    let adapter = KeyId::parse("ingress/adapter").unwrap();
    let keys = source(&writer, &adapter);
    let v = Verifier {
        keys: &keys,
        now: now(),
    };
    let auth = Authority {
        ledger: "ledger-a",
        issuer: ISSUER,
        realm: REALM,
        generation: 4,
        scope: SCOPE,
        key: &writer,
        ingress_key: &adapter,
    };
    let root = session("root", "parent-principal", "parent-agent");
    let child = session("child", "child-principal", "child-agent");
    let mut db = Connection::open_in_memory().unwrap();
    db.execute_batch(writ_ledger_sqlite::SCHEMA).unwrap();

    let empty = Head {
        revision: 0,
        history: auth.empty_history().unwrap(),
    };
    db.execute("INSERT INTO meta VALUES ('ledger_id',?1)", [auth.ledger])
        .unwrap();
    for (id, byte) in [(&writer, 1), (&adapter, 2)] {
        db.execute(
            "INSERT INTO key_registry VALUES (?1,'ingress',?2)",
            (id.as_str(), MaterialDigest::of(&[byte; 32]).as_str()),
        )
        .unwrap();
    }
    db.execute(
        "INSERT INTO delegation_authorities VALUES (?1,?2,?3,?4,?5,?6,?7,?8,0,?9)",
        rusqlite::params![
            SCOPE.tenant,
            SCOPE.project,
            auth.ledger,
            ISSUER,
            REALM,
            auth.generation,
            writer.as_str(),
            adapter.as_str(),
            empty.history.as_str()
        ],
    )
    .unwrap();
    let first = append(
        &mut db,
        &auth,
        &v,
        &empty,
        Transition::Open {
            binding: root,
            parent: None,
        },
    );
    let parent_request = request(root, None);
    let (parent_ingress, parent_proof, parent_members) =
        proof(&mut db, &auth, &v, &parent_request, root);
    let reviewer = SubjectId::new("passkey", "reviewer");
    add_reviewer(&db, &reviewer);
    let head_seal = sign(&auth.head_document(&first).unwrap(), ISSUER, &writer, 1);
    let tx = db.transaction().unwrap();
    let parent_binding = auth
        .separation_binding(
            &tx,
            &v,
            &Evidence {
                connection: root,
                request: &parent_request,
                members: &parent_members,
                current: &first,
                head_seal: &head_seal,
                request_seal: &parent_proof,
                ingress_seal: &parent_ingress,
            },
            &reviewer,
        )
        .unwrap()
        .lineage()
        .clone();
    tx.commit().unwrap();
    let second = append(
        &mut db,
        &auth,
        &v,
        &first,
        Transition::Open {
            binding: child,
            parent: Some(root.session),
        },
    );
    let child_request = request(child, Some(root.session.id));
    let (ingress_seal, request_seal, members) = proof(&mut db, &auth, &v, &child_request, child);
    let head_seal = sign(&auth.head_document(&second).unwrap(), ISSUER, &writer, 1);
    let evidence = Evidence {
        connection: child,
        request: &child_request,
        members: &members,
        current: &second,
        head_seal: &head_seal,
        request_seal: &request_seal,
        ingress_seal: &ingress_seal,
    };
    let tx = db.transaction().unwrap();
    // Signoff and approval use the enrolled subject and every individual member's realm.
    for excluded in [root.principal, root.agent, child.principal, child.agent] {
        tx.execute(
            "INSERT INTO enrollment_links VALUES(?1,?2,?3,?4)",
            (&reviewer.issuer, &reviewer.subject, REALM, excluded),
        )
        .unwrap();
        assert!(matches!(
            auth.separation_binding(&tx, &v, &evidence, &reviewer),
            Err(StoreError::Separation)
        ));
        tx.execute("DELETE FROM enrollment_links", []).unwrap();
        let same = SubjectId::new("passkey", &excluded.to_uppercase());
        add_reviewer(&tx, &same);
        assert!(matches!(
            auth.separation_binding(&tx, &v, &evidence, &same),
            Err(StoreError::Separation)
        ));
    }
    let leaf = auth
        .separation_binding(&tx, &v, &evidence, &reviewer)
        .unwrap();
    assert_eq!(leaf.agent(), child.agent);
    assert!(leaf.require_lineage(Some(parent_binding.as_str())).is_err());
    assert!(leaf.require_lineage(None).is_err());
    leaf.require_lineage(Some(leaf.lineage().as_str())).unwrap();
    assert_ne!(leaf.lineage(), &parent_binding);
    for (id, byte) in [(&writer, 1), (&adapter, 2)] {
        tx.execute_batch("SAVEPOINT revoke").unwrap();
        tx.execute(
            "INSERT INTO ledger_sequence(kind,reference) VALUES('key_revocation','r')",
            [],
        )
        .unwrap();
        tx.execute("INSERT INTO key_revocations(scope,key_id,material_digest,purpose,revoked_at,actor,reason,ledger_seq)
            VALUES('material',?1,?2,'ingress','2026-12-08T00:00:00Z','operator','retired',last_insert_rowid())",
            (id.as_str(),MaterialDigest::of(&[byte;32]).as_str())).unwrap();
        assert!(matches!(
            auth.separation_binding(&tx, &v, &evidence, &reviewer),
            Err(StoreError::Authority)
        ));
        tx.execute_batch("ROLLBACK TO revoke; RELEASE revoke")
            .unwrap();
    }
    tx.execute(
        "UPDATE subjects SET revoked_at='2026-12-08T00:00:00Z' WHERE issuer=?1 AND subject=?2",
        (&reviewer.issuer, &reviewer.subject),
    )
    .unwrap();
    assert!(matches!(
        auth.separation_binding(&tx, &v, &evidence, &reviewer),
        Err(StoreError::Separation)
    ));
    tx.execute(
        "UPDATE subjects SET revoked_at=NULL WHERE issuer=?1 AND subject=?2",
        (&reviewer.issuer, &reviewer.subject),
    )
    .unwrap();
    let mut changed = child_request.clone();
    if let Value::Obj(ref mut m) = changed {
        m.insert("idempotency_key".into(), s("other"));
    }
    let ordered = members.as_arr().unwrap();
    let mut replaced = ordered.to_vec();
    replaced[0] = json::obj([("principal", s("foreign-root"))]);
    for altered in [
        Vec::new(),
        ordered[1..].to_vec(),
        ordered.iter().cloned().rev().collect(),
        replaced,
    ] {
        let altered = Value::Arr(altered);
        let altered_envelope = auth
            .ingress_document(&child_request, child, &altered)
            .unwrap();
        let altered_seal = sign(&altered_envelope, REALM, &adapter, 2);
        assert!(matches!(
            auth.separation_binding(
                &tx,
                &v,
                &Evidence {
                    members: &altered,
                    ingress_seal: &altered_seal,
                    ..evidence
                },
                &reviewer
            ),
            Err(StoreError::Authority)
        ));
    }
    let different_seal = sign(
        &auth.ingress_document(&changed, child, &members).unwrap(),
        REALM,
        &adapter,
        2,
    );
    assert!(matches!(
        auth.separation_binding(
            &tx,
            &v,
            &Evidence {
                request: &changed,
                ingress_seal: &different_seal,
                ..evidence
            },
            &reviewer
        ),
        Err(StoreError::Authority)
    ));
    let other_epoch = Authority {
        generation: 5,
        ..auth
    };
    assert!(matches!(
        other_epoch.separation_binding(&tx, &v, &evidence, &reviewer),
        Err(StoreError::Authority)
    ));
    tx.execute(
        "UPDATE delegation_events SET principal='substituted' WHERE revision=1",
        [],
    )
    .unwrap();
    assert!(matches!(
        auth.separation_binding(&tx, &v, &evidence, &reviewer),
        Err(StoreError::Authority)
    ));
    tx.rollback().unwrap();
    let closed = append(&mut db, &auth, &v, &second, Transition::Close(root.session));
    let root_again = SessionBinding {
        session: SessionRef {
            generation: 2,
            ..root.session
        },
        ..root
    };
    let fourth = append(
        &mut db,
        &auth,
        &v,
        &closed,
        Transition::Open {
            binding: root_again,
            parent: None,
        },
    );
    let latest = sign(&auth.head_document(&fourth).unwrap(), ISSUER, &writer, 1);
    let tx = db.transaction().unwrap();
    assert!(matches!(
        auth.separation_binding(&tx, &v, &evidence, &reviewer),
        Err(StoreError::Authority)
    ));
    assert!(matches!(
        auth.separation_binding(
            &tx,
            &v,
            &Evidence {
                current: &fourth,
                head_seal: &latest,
                ..evidence
            },
            &reviewer
        ),
        Err(StoreError::Authority)
    ));
}

#[test]
fn version_six_upgrade_preserves_history_and_only_the_pinned_writer_appends_across_restart() {
    use writ_broker::clock::{observe, FixedClock};
    use writ_ledger_sqlite::{SqliteLedger, SCHEMA_V6};
    let dir = std::env::temp_dir().join(format!(
        "writ-authenticated-lifecycle-{}",
        std::process::id()
    ));
    std::fs::create_dir(&dir).unwrap();
    let path = dir.join("ledger.db");
    let ledger_id = "1234567890abcdef1234567890abcdef";
    let writer = KeyId::parse("ingress/delegation").unwrap();
    let adapter = KeyId::parse("ingress/adapter").unwrap();
    let keys = source(&writer, &adapter);
    let authority = Authority {
        ledger: ledger_id,
        issuer: ISSUER,
        realm: REALM,
        generation: 5,
        scope: SCOPE,
        key: &writer,
        ingress_key: &adapter,
    };
    let initial = Head {
        revision: 0,
        history: authority.empty_history().unwrap(),
    };
    let event = Row {
        scope: SCOPE,
        revision: 1,
        transition: Transition::Open {
            binding: session("s", "actor", "agent"),
            parent: None,
        },
    };
    let first = Head {
        revision: 1,
        history: authority.next_history(&initial, event).unwrap(),
    };
    let seal = sign(
        &authority.head_document(&first).unwrap(),
        ISSUER,
        &writer,
        1,
    );
    {
        let old = Connection::open(&path).unwrap();
        old.pragma_update(None, "journal_mode", "WAL").unwrap();
        old.execute_batch(SCHEMA_V6).unwrap();
        old.execute("INSERT INTO meta VALUES('ledger_id',?1)", [ledger_id])
            .unwrap();
        old.execute(
            "INSERT INTO ledger_sequence(kind,reference) VALUES('decision','original')",
            [],
        )
        .unwrap();
        old.execute("INSERT INTO grants(label,binding,expires_s,expires_ns,max_uses,uses) VALUES ('historical','old',42,0,1,0)",[]).unwrap();
    }
    drop(SqliteLedger::open(&path).unwrap());
    let ledger = SqliteLedger::upgrade(&path).unwrap();
    let clock = FixedClock::new(now());
    let at = observe(&clock, &mut &ledger).unwrap();
    assert!(matches!(
        ledger
            .record_session_event(&authority, &keys, &at, &initial, event, &seal)
            .unwrap(),
        Err(StoreError::Authority)
    ));
    drop(ledger);
    {
        let db = Connection::open(&path).unwrap();
        add_reviewer(&db, &SubjectId::new("passkey", "reviewer"));
        for (id, byte) in [(&writer, 1), (&adapter, 2)] {
            db.execute(
                "INSERT INTO key_registry VALUES (?1,'ingress',?2)",
                (id.as_str(), MaterialDigest::of(&[byte; 32]).as_str()),
            )
            .unwrap();
        }
        db.execute(
            "INSERT INTO delegation_authorities VALUES (?1,?2,?3,?4,?5,?6,?7,?8,0,?9)",
            rusqlite::params![
                SCOPE.tenant,
                SCOPE.project,
                authority.ledger,
                ISSUER,
                REALM,
                authority.generation,
                writer.as_str(),
                adapter.as_str(),
                initial.history.as_str()
            ],
        )
        .unwrap();
        assert_eq!(
            db.query_row("SELECT count(*) FROM legacy_grants", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            0
        );
        assert_eq!(
            db.query_row(
                "SELECT binding FROM grants WHERE label='historical'",
                [],
                |r| r.get::<_, String>(0)
            )
            .unwrap(),
            "old"
        );
        assert_eq!(
            db.query_row(
                "SELECT reference FROM ledger_sequence WHERE seq=1",
                [],
                |r| r.get::<_, String>(0)
            )
            .unwrap(),
            "original"
        );
    }
    for _ in 0..2 {
        let ledger = SqliteLedger::open(&path).unwrap();
        let at = observe(&clock, &mut &ledger).unwrap();
        assert_eq!(
            ledger
                .record_session_event(&authority, &keys, &at, &initial, event, &seal)
                .unwrap()
                .unwrap()
                .history,
            first.history
        );
    }
    let db = Connection::open(&path).unwrap();
    assert_eq!(
        db.query_row("SELECT count(*) FROM delegation_events", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        1
    );
    drop(db);
    {
        let ledger = SqliteLedger::open(&path).unwrap();
        verify_service_preparation(&ledger, &path, &authority, &keys, &first, &seal);
    }
    std::fs::remove_dir_all(dir).unwrap();
}

fn verify_service_preparation(
    mut ledger: &writ_ledger_sqlite::SqliteLedger,
    path: &std::path::Path,
    authority: &Authority<'_>,
    keys: &MemoryKeySource,
    first: &Head,
    first_seal: &Value,
) {
    use writ_broker::clock::{observe, FixedClock};
    use writ_ledger_sqlite::{OsActor, RevocationScope};
    let at = observe(&FixedClock::new(now()), &mut ledger).unwrap();
    let root = session("s", "actor", "agent");
    let write = |previous: &Head, transition| {
        let row = Row {
            scope: SCOPE,
            revision: previous.revision + 1,
            transition,
        };
        let head = Head {
            revision: row.revision,
            history: authority.next_history(previous, row).unwrap(),
        };
        let seal = sign(
            &authority.head_document(&head).unwrap(),
            ISSUER,
            authority.key,
            1,
        );
        ledger
            .record_session_event(authority, keys, &at, previous, row, &seal)
            .unwrap()
            .unwrap();
        (head, seal)
    };
    let child = session("sub", "actor2", "agent2");
    let (current, head_seal) = write(
        first,
        Transition::Open {
            binding: child,
            parent: Some(root.session),
        },
    );
    let prepare = |connection, current, head_seal, client_key| {
        let mut fields = request(connection, None).as_obj().unwrap().clone();
        fields.insert("agent_id".into(), Value::Null);
        fields.insert("idempotency_key".into(), s(client_key));
        ledger
            .prepare_session_request(
                authority,
                keys,
                &at,
                Preparation {
                    connection,
                    current,
                    head_seal,
                    base: Value::Obj(fields),
                },
                std::time::Duration::from_secs(30),
            )
            .unwrap()
    };
    let prepared = prepare(child, &current, &head_seal, "original").unwrap();
    let mut bindings = IngressBindings::new();
    assert!(bindings.bind(REALM, authority.ingress_key.clone()));
    let verified = verify_ingress_keyed(
        &prepared.envelope,
        Some(&prepared.ingress_seal),
        keys,
        &bindings,
        at.at(),
    )
    .unwrap();
    let raw = prepared.envelope.get("action_request").unwrap();
    assert_eq!(raw.get("agent_id"), Some(&s(child.agent)));
    assert_eq!(raw.get("parent_session_id"), Some(&s(root.session.id)));
    assert_eq!(
        prepared.attestation.get("request"),
        Some(&s(verified.fingerprint().as_str()))
    );
    assert!(
        verify_ingress_keyed(raw, Some(&prepared.ingress_seal), keys, &bindings, at.at()).is_err()
    );
    let first_approval;
    {
        let attested = sign(&prepared.attestation, ISSUER, authority.key, 1);
        let mut reader =
            Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap();
        let tx = reader.transaction().unwrap();
        let evidence = Evidence {
            connection: child,
            request: raw,
            members: prepared.envelope.get("members").unwrap(),
            current: &current,
            head_seal: &head_seal,
            request_seal: &attested,
            ingress_seal: &prepared.ingress_seal,
        };
        first_approval = check_pending_approval(
            ledger,
            authority,
            keys,
            at,
            &evidence,
            &prepared.attestation,
        );
        let reviewer = SubjectId::new("passkey", "reviewer");
        assert_eq!(
            authority
                .separation_binding(&tx, &Verifier { keys, now: at.at() }, &evidence, &reviewer)
                .unwrap()
                .agent(),
            child.agent
        );
    }
    let changed = prepare(child, &current, &head_seal, "changed").unwrap();
    assert_eq!(
        prepared.attestation.get("chain"),
        changed.attestation.get("chain")
    );
    assert_ne!(
        prepared.attestation.get("request"),
        changed.attestation.get("request")
    );
    assert!(prepare(child, first, first_seal, "old-head").is_err());
    assert!(prepare(child, &current, first_seal, "wrong-seal").is_err());
    let (closed, _) = write(&current, Transition::Close(child.session));
    let reissued = SessionBinding {
        session: SessionRef {
            generation: 2,
            ..child.session
        },
        ..child
    };
    let (next, seal) = write(
        &closed,
        Transition::Open {
            binding: reissued,
            parent: Some(root.session),
        },
    );
    assert!(prepare(child, &next, &seal, "old-generation").is_err());
    let updated = prepare(reissued, &next, &seal, "after-reissue").unwrap();
    assert_ne!(
        prepared.attestation.get("chain"),
        updated.attestation.get("chain")
    );
    let current_evidence = Evidence {
        connection: reissued,
        members: updated.envelope.get("members").unwrap(),
        request: updated.envelope.get("action_request").unwrap(),
        current: &next,
        head_seal: &seal,
        request_seal: &sign(&updated.attestation, ISSUER, authority.key, 1),
        ingress_seal: &updated.ingress_seal,
    };
    let next_approval = check_pending_approval(
        ledger,
        authority,
        keys,
        at,
        &current_evidence,
        &updated.attestation,
    );
    assert_ne!(first_approval, next_approval);
    ledger
        .revoke_key(
            &RevocationScope::KeyId {
                purpose: KeyPurpose::Ingress,
                key_id: authority.ingress_key.clone(),
            },
            "retired",
            &OsActor { uid: 0, pid: 1 },
            at.at(),
        )
        .unwrap()
        .unwrap();
    assert!(prepare(reissued, &next, &seal, "revoked").is_err());
}

fn check_pending_approval(
    ledger: &writ_ledger_sqlite::SqliteLedger,
    authority: &Authority<'_>,
    keys: &MemoryKeySource,
    at: writ_broker::clock::ObservedTime,
    evidence: &Evidence<'_>,
    attestation: &Value,
) -> String {
    use writ_broker::approval::ApprovalStatus;
    use writ_broker::approval_store::ApprovalLedger;
    use writ_broker::policy::{ActivePolicy, PolicyState};
    use writ_broker::store::ExecuteLedger;
    use writ_broker::writ_kernel::policy::load_bundle;
    let bundle = json::parse(br#"{"contract_version":"2.0","bundle_id":"delegated","version":"1","publisher":"fixture",
        "known_capabilities":["file.write"],"trusted_principal_issuers":["adapter"],
        "statements":[{"statement_id":"review","effect":"require_approval","action_kinds":["file.write"],
            "resource_prefixes":["file:t/p/"],"reason_code":"REVIEW_REQUIRED"}]}"#).unwrap();
    let policy = ActivePolicy::new(PolicyState::loaded(load_bundle(&bundle).unwrap()));
    let missing = ActivePolicy::new(PolicyState::Absent);
    assert!(ledger
        .record_delegated_approval(authority, keys, at, &missing.shared(), evidence)
        .unwrap()
        .is_err());
    let forged = Evidence {
        request_seal: evidence.ingress_seal,
        ..*evidence
    };
    assert!(ledger
        .record_delegated_approval(authority, keys, at, &policy.shared(), &forged)
        .unwrap()
        .is_err());
    let id = ledger
        .record_delegated_approval(authority, keys, at, &policy.shared(), evidence)
        .unwrap()
        .unwrap();
    let (stored, status) = ledger.approval_request(&id).unwrap().unwrap();
    assert_eq!(status, ApprovalStatus::Pending);
    assert_eq!(
        stored.context().get("context"),
        Some(&s("writ.approval-request-context.v2"))
    );
    assert_eq!(
        stored.context().get("request_fingerprint"),
        attestation.get("request")
    );
    let reviewer = SubjectId::new("passkey", "reviewer");
    for (name, allowed) in [
        ("actor", false),
        ("agent", false),
        ("actor2", false),
        ("agent2", false),
        ("independent", true),
    ] {
        let enrollment = writ_broker::human::EnrollmentRecord::new(
            &writ_broker::human::LedgerCapability::for_ledger_implementation(),
            reviewer.clone(),
            vec![SubjectId::new(REALM, name)],
            at.at(),
            SubjectId::new("ops", "enroller"),
        )
        .unwrap();
        assert_eq!(
            stored.check_reviewer(&reviewer, Some(&enrollment)).is_ok(),
            allowed
        );
    }
    let lineage = stored.session_lineage().unwrap();
    assert_eq!(lineage.get("members").unwrap().as_arr().unwrap().len(), 2);
    assert_eq!(
        lineage.get("binding").unwrap().get("issuer"),
        Some(&s(ISSUER))
    );
    assert_eq!(
        ledger
            .record_delegated_approval(authority, keys, at, &policy.shared(), evidence)
            .unwrap()
            .unwrap(),
        id
    );
    assert!(ledger.record_approval_request(&stored).is_err());
    id
}
