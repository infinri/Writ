//! Read-only adapter for a host-owned management credential and grant catalog.
use crate::{valid_label, Authenticator, Grant, PinnedPrincipal, Principal, Realm, Role, Scope};
use rusqlite::{Connection, OpenFlags};
use std::time::{SystemTime, UNIX_EPOCH};
use std::{cell::RefCell, path::PathBuf};
use writ_kernel::json::Digest;

pub const MEMORY_STEWARD_SCHEMA: &str = include_str!("memory_stewards.sql");
pub const KNOWLEDGE_CURATOR_SCHEMA: &str = include_str!("knowledge_curators.sql");
/// Additive ordering guards for the existing credential audit stream.
pub const AUDIT_ORDER_SCHEMA: &str = include_str!("identity_audit_order.sql");
pub const OPERATOR_SCHEMA: &str = include_str!("knowledge_operators.sql");
pub const INSTALLATION_ADMIN_SCHEMA: &str = include_str!("installation_admins.sql");
pub const CATALOG_SCHEMA: &str = concat!(
    include_str!("identity.sql"),
    "\n",
    include_str!("installation_admins.sql"),
    "\n",
    include_str!("memory_stewards.sql"),
    "\n",
    include_str!("knowledge_curators.sql"),
    "\n",
    include_str!("identity_audit_order.sql"),
    "\n",
    include_str!("knowledge_operators.sql")
);

pub struct CatalogAuthority(pub PathBuf);

struct Session {
    transaction: RefCell<Connection>,
    credential_id: String,
    principal: Principal,
    issued: i64,
    expires: i64,
}

// Historical identity catalogs predate the optional local administration migration.
fn has_local_administration(db: &Connection) -> rusqlite::Result<bool> {
    db.query_row(
        "SELECT EXISTS(SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='local_admin_installation')",
        [],
        |row| row.get(0),
    )
}

impl PinnedPrincipal for Session {
    fn principal(&self) -> &Principal {
        &self.principal
    }

    fn installation_admin(&self, scope: &Scope, installation: &str) -> bool {
        if self.principal.realm != Realm::Management || !self.still_valid() {
            return false;
        }
        let Ok(db) = self.transaction.try_borrow() else {
            return false;
        };
        let query = match has_local_administration(&db) {
            Ok(true) => "SELECT EXISTS(SELECT 1 FROM installation_admins WHERE subject=?1 AND tenant=?2 AND project=?3 AND installation=?4)
                AND NOT EXISTS(SELECT 1 FROM local_projects WHERE tenant=?2 AND project=?3 AND archived=1)
                AND NOT EXISTS(SELECT 1 FROM local_project_accounts WHERE tenant=?2 AND project=?3 AND subject=?1 AND active=0)",
            Ok(false) => "SELECT EXISTS(SELECT 1 FROM installation_admins WHERE subject=?1 AND tenant=?2 AND project=?3 AND installation=?4)",
            Err(_) => return false,
        };
        db.query_row(
            query,
            (
                &self.principal.subject,
                &scope.tenant,
                &scope.project,
                installation,
            ),
            |row| row.get(0),
        )
        .unwrap_or(false)
    }

    fn search_subjects(
        &self,
        scope: &Scope,
        term: &str,
        limit: i64,
    ) -> crate::Result<Vec<writ_kernel::json::Value>> {
        use crate::{Error, Role};
        use writ_kernel::json;
        if !self.still_valid()
            || self.principal.realm != Realm::Management
            || !self
                .principal
                .grants
                .iter()
                .any(|g| g.scope == *scope && g.role == Role::SecurityAuditor)
        {
            return Err(Error::NotFound);
        }
        let mut db = self
            .transaction
            .try_borrow_mut()
            .map_err(|_| Error::Unavailable)?;
        let start = std::time::Instant::now();
        db.progress_handler(
            500,
            Some(move || start.elapsed() >= std::time::Duration::from_secs(1)),
        )
        .map_err(|_| Error::Unavailable)?;
        let has_integrations: bool = db.query_row(
            "SELECT EXISTS(SELECT 1 FROM main.sqlite_schema WHERE name='integration_admins' AND type='table')",
            [], |r| r.get(0)).map_err(|_|Error::Unavailable)?;
        let additional = if has_integrations {
            " UNION SELECT subject FROM integration_admins WHERE tenant=?1 AND project=?2"
        } else {
            ""
        };
        let search = format!("SELECT DISTINCT p.subject FROM principals p JOIN (
            SELECT subject FROM scoped_grants WHERE tenant=?1 AND project=?2
            UNION SELECT subject FROM installation_admins WHERE tenant=?1 AND project=?2
            UNION SELECT subject FROM memory_stewards WHERE tenant=?1 AND project=?2
            UNION SELECT subject FROM knowledge_curators WHERE tenant=?1 AND project=?2
            UNION SELECT subject FROM knowledge_operators WHERE tenant=?1 AND project=?2 {additional}
            ) g USING(subject) WHERE p.active=1 AND p.realm='management' AND instr(lower(p.subject),lower(?3))>0
            ORDER BY p.subject LIMIT ?4");
        let mut query = db.prepare(&search).map_err(|_| Error::Unavailable)?;
        let rows = query
            .query_map(
                rusqlite::params![scope.tenant, scope.project, term, limit],
                |r| Ok(json::obj([("subject", json::s(&r.get::<_, String>(0)?))])),
            )
            .map_err(|_| Error::Unavailable)?;
        rows.collect::<std::result::Result<_, _>>()
            .map_err(|_| Error::Unavailable)
    }

    fn grant_history(
        &self,
        scope: &Scope,
        after: i64,
        through: Option<i64>,
    ) -> crate::Result<writ_kernel::json::Value> {
        use crate::Error;
        use writ_kernel::json::{self, Value};
        if self.principal.realm != Realm::Management
            || !self.still_valid()
            || !self
                .principal
                .grants
                .iter()
                .any(|grant| grant.scope == *scope && grant.role == Role::SecurityAuditor)
        {
            return Err(Error::Unauthorized);
        }
        // Bound the read transaction even on a pre-index catalog.
        let start = std::time::Instant::now();
        let mut transaction = self
            .transaction
            .try_borrow_mut()
            .map_err(|_| Error::Unavailable)?;
        transaction
            .progress_handler(
                500,
                Some(move || start.elapsed() >= std::time::Duration::from_secs(5)),
            )
            .map_err(|_| Error::Unavailable)?;
        let head: i64 = transaction.query_row(
            "SELECT coalesce(max(seq),0) FROM credential_audit WHERE tenant=? AND project=? AND change IN ('grant.added','grant.removed')",
            (&scope.tenant, &scope.project), |r| r.get(0)).map_err(|_| Error::Unavailable)?;
        let end = through.unwrap_or(head);
        if !(0..=json::MAX_SAFE_INTEGER).contains(&head) || end > head || after < 0 || after > end {
            return Err(Error::RevisionConflict);
        }
        let has_installations: bool = transaction.query_row(
            "SELECT EXISTS(SELECT 1 FROM main.sqlite_schema WHERE name='installation_grant_sources' AND type='table')",
            [], |r| r.get(0)).map_err(|_| Error::Unavailable)?;
        let from = if has_installations {
            "SELECT a.seq,a.happened,a.change,a.subject,a.role,i.installation
             FROM credential_audit a LEFT JOIN installation_grant_sources i ON i.seq=a.seq"
        } else {
            "SELECT a.seq,a.happened,a.change,a.subject,a.role,NULL FROM credential_audit a"
        };
        let select = format!(
            "{from} WHERE a.tenant=? AND a.project=? AND a.seq>? AND a.seq<=?
             AND a.change IN ('grant.added','grant.removed') ORDER BY a.seq LIMIT 101"
        );
        let mut query = transaction
            .prepare(&select)
            .map_err(|_| Error::Unavailable)?;
        let rows = query
            .query_map(
                rusqlite::params![scope.tenant, scope.project, after, end],
                |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, String>(3)?,
                        r.get::<_, String>(4)?,
                        r.get::<_, Option<String>>(5)?,
                    ))
                },
            )
            .map_err(|_| Error::Unavailable)?;
        let mut events = Vec::new();
        let mut last = after;
        let mut next = Value::Null;
        let mut includes_installation = false;
        for row in rows {
            let (seq, at, change, subject, role, installation) =
                row.map_err(|_| Error::Unavailable)?;
            if !(0..=json::MAX_SAFE_INTEGER).contains(&at)
                || !valid_label(&subject)
                || !valid_label(&role)
                || (role == "installation-admin") != installation.is_some()
                || installation.as_deref().is_some_and(|id| !valid_label(id))
            {
                return Err(Error::Unavailable);
            }
            if events.len() == 100 {
                next = Value::Int(last);
                break;
            }
            let mut event = json::Map::from([
                ("sequence".into(), Value::Int(seq)),
                ("at".into(), Value::Int(at)),
                ("change".into(), json::s(&change)),
                ("subject".into(), json::s(&subject)),
                ("role".into(), json::s(&role)),
            ]);
            if let Some(id) = installation {
                includes_installation = true;
                event.insert("installation".into(), json::s(&id));
            }
            events.push(Value::Obj(event));
            last = seq;
        }
        let page = json::obj([
            (
                "contract",
                json::s(if includes_installation {
                    "writ-scoped-grant-history/2"
                } else {
                    "writ-scoped-grant-history/1"
                }),
            ),
            ("tenant", json::s(&scope.tenant)),
            ("project", json::s(&scope.project)),
            ("after", Value::Int(after)),
            ("through", Value::Int(end)),
            ("next_after", next),
            ("events", Value::Arr(events)),
        ]);
        let digest = Digest::of_bytes(page.to_json_text().as_bytes());
        Ok(json::obj([
            ("page", page),
            ("page_digest", json::s(digest.as_str())),
        ]))
    }

    fn session_binding(&self) -> Option<(String, i64)> {
        let sequence: i64 = self
            .transaction
            .try_borrow()
            .ok()?
            .query_row("SELECT MAX(seq) FROM credential_audit", [], |row| {
                row.get(0)
            })
            .ok()?;
        Some((self.credential_id.clone(), sequence))
    }

    fn still_valid(&self) -> bool {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .ok()
            .and_then(|elapsed| i64::try_from(elapsed.as_secs()).ok())
            .is_some_and(|now| (self.issued..self.expires).contains(&now))
    }
}

impl CatalogAuthority {
    fn session(&self, token: &[u8]) -> Option<Session> {
        if !(32..=crate::MAX_CREDENTIAL).contains(&token.len()) {
            return None;
        }
        if !std::fs::symlink_metadata(&self.0).ok()?.is_file() {
            return None;
        }
        let db = Connection::open_with_flags(
            &self.0,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .ok()?;
        db.busy_timeout(std::time::Duration::from_millis(200))
            .ok()?;
        db.execute_batch("PRAGMA trusted_schema=OFF; BEGIN").ok()?;
        if db
            .query_row("PRAGMA application_id", [], |row| row.get::<_, i64>(0))
            .ok()?
            != 1464421681
            || db
                .query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))
                .ok()?
                != 1
        {
            return None;
        }
        let fingerprint = Digest::of_bytes(token);
        let (subject, realm, issued, expires): (String,String,i64,i64) = db.query_row(
            "SELECT p.subject,p.realm,c.issued,c.expires FROM credentials c JOIN principals p USING(subject)
             WHERE c.fingerprint=?1 AND p.active=1 AND c.revoked=0",
            [fingerprint.as_str()], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))
        ).ok()?;
        // Only rollback journaling orders a credential writer's commit against this read guard.
        let mode: String = db
            .query_row("PRAGMA journal_mode", [], |row| row.get(0))
            .ok()?;
        if !matches!(mode.as_str(), "delete" | "persist" | "truncate") || !valid_label(&subject) {
            return None;
        }
        let realm = match realm.as_str() {
            "management" => Realm::Management,
            "management-service" => Realm::ManagementService,
            _ => return None,
        };
        let mut grants = Vec::new();
        {
            let mut grant_sql =
                String::from("SELECT tenant, project, role, 0 FROM scoped_grants WHERE subject=?1");
            for (table, role) in [
                ("memory_stewards", "memory-steward"),
                ("knowledge_curators", "knowledge-curator"),
                ("knowledge_operators", "operator"),
                ("integration_admins", "integration-admin"),
            ] {
                let exists: bool = db.query_row(
                    "SELECT EXISTS(SELECT 1 FROM main.sqlite_schema WHERE name=? AND type='table')",
                    [table], |row| row.get(0)).ok()?;
                if exists {
                    grant_sql.push_str(&format!(
                        " UNION ALL SELECT tenant, project, '{role}', 1 FROM {table} WHERE subject=?1"
                    ));
                }
            }
            grant_sql.push_str(" LIMIT 129");
            let scoped_state = has_local_administration(&db).ok()?;
            if scoped_state {
                grant_sql = format!("SELECT g.*,
                    NOT EXISTS(SELECT 1 FROM local_projects p WHERE (p.tenant,p.project)=(g.tenant,g.project) AND p.archived=1)
                    AND NOT EXISTS(SELECT 1 FROM local_project_accounts a WHERE (a.tenant,a.project)=(g.tenant,g.project) AND a.subject=?1 AND a.active=0)
                    FROM ({grant_sql}) g");
            }
            let mut count = 0;
            let mut query = db.prepare(&grant_sql).ok()?;
            let mut rows = query.query([&subject]).ok()?;
            while let Some(row) = rows.next().ok()? {
                let scope = Scope {
                    tenant: row.get(0).ok()?,
                    project: row.get(1).ok()?,
                };
                count += 1;
                if !valid_label(&scope.tenant) || !valid_label(&scope.project) || count > 128 {
                    return None;
                }
                let extension: bool = row.get(3).ok()?;
                let role = match row.get::<_, String>(2).ok()?.as_str() {
                    "viewer" => Role::Viewer,
                    "policy-author" => Role::PolicyAuthor,
                    "publisher" => Role::Publisher,
                    "waiver-operator" => Role::WaiverOperator,
                    "security-auditor" => Role::SecurityAuditor,
                    "memory-steward" if extension => Role::MemorySteward,
                    "knowledge-curator" if extension => Role::KnowledgeCurator,
                    "operator" if extension => Role::Operator,
                    "integration-admin" if extension => Role::IntegrationAdmin,
                    _ => return None,
                };
                if scoped_state && !row.get::<_, bool>(4).ok()? {
                    continue;
                }
                grants.push(Grant { scope, role });
            }
        }
        let session = Session {
            transaction: RefCell::new(db),
            credential_id: format!("session-{}", fingerprint.hex()),
            principal: Principal {
                subject,
                realm,
                grants,
            },
            issued,
            expires,
        };
        session.still_valid().then_some(session)
    }
}

impl Authenticator for CatalogAuthority {
    fn pin_requests(&self) -> bool {
        true
    }

    fn credential_metadata(&self, credential: &[u8]) -> Option<writ_kernel::json::Value> {
        use writ_kernel::json::{self, Value};
        let session = self.session(credential)?;
        Some(json::obj([
            (
                "fingerprint",
                json::s(Digest::of_bytes(credential).as_str()),
            ),
            ("subject", json::s(&session.principal.subject)),
            ("purpose", json::s("management-authentication")),
            ("status", json::s("active")),
            ("created", Value::Int(session.issued)),
            ("expires", Value::Int(session.expires)),
            (
                "last_used",
                Value::Int(
                    i64::try_from(SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs())
                        .ok()?,
                ),
            ),
        ]))
    }

    fn authenticate(&self, credential: &[u8]) -> Option<Principal> {
        self.session(credential).map(|session| session.principal)
    }

    fn pin(&self, credential: &[u8]) -> Option<Box<dyn PinnedPrincipal + '_>> {
        Some(Box::new(self.session(credential)?))
    }
}
