//! Scoped, best-effort reports from the independently pinned installation observer.
use super::*;
use writ_kernel::json::Map;
use writ_policy_management_lab::Role;

const COMPONENTS: [&str; 5] = ["kernel", "broker", "adapters", "indexes", "graph"];
const CLASSES: [&str; 5] = [
    "pending_approval",
    "expiring_key",
    "stale_index",
    "unknown_effect",
    "unverified_integration",
];

fn optional_int(value: Option<i64>) -> Value {
    value.map_or(Value::Null, Value::Int)
}

pub(super) fn metrics(
    observer: &Observer,
    scope: &Scope,
    guard: &dyn PinnedPrincipal,
    window: i64,
) -> Result<Value> {
    let db = observer.open()?;
    let now = crate::source_lifecycle::local_time(guard)?;
    let mut components = Vec::new();
    for component in COMPONENTS {
        let bounds = params![scope.tenant, scope.project, component, now - window, now];
        let (operations,failed,decisions,timed,success,failure,unknown):(i64,i64,i64,i64,i64,i64,i64)=db.query_row(
            "SELECT count(*),count(*) FILTER(WHERE failed=1),count(*) FILTER(WHERE kind='decision'),
             count(duration_us) FILTER(WHERE kind='decision'),count(*) FILTER(WHERE outcome='observed_success'),
             count(*) FILTER(WHERE outcome='observed_failure'),count(*) FILTER(WHERE outcome='unknown_reconcile')
             FROM metric_event WHERE tenant=? AND project=? AND component=? AND occurred_at>? AND occurred_at<=?",
            bounds,|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?,r.get(5)?,r.get(6)?))).map_err(|_|Error::Unavailable)?;
        let latency = if timed == 0 {
            None
        } else {
            let rank = timed - (timed / 20) - 1;
            Some(db.query_row("SELECT duration_us FROM metric_event WHERE tenant=? AND project=? AND component=?
                AND occurred_at>? AND occurred_at<=? AND kind='decision' AND duration_us IS NOT NULL
                ORDER BY duration_us LIMIT 1 OFFSET ?",params![scope.tenant,scope.project,component,now-window,now,rank],|r|r.get(0)).map_err(|_|Error::Unavailable)?)
        };
        let (samples,rss,disk):(i64,Option<i64>,Option<i64>)=db.query_row(
            "SELECT count(*),max(rss_bytes),max(disk_bytes) FROM resource_sample WHERE tenant=? AND project=? AND component=? AND sampled_at>? AND sampled_at<=?",
            bounds,|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).map_err(|_|Error::Unavailable)?;
        let outcomes = if component == "broker" && success + failure + unknown > 0 {
            json::obj([
                ("observed_success", Value::Int(success)),
                ("observed_failure", Value::Int(failure)),
                ("unknown_reconcile", Value::Int(unknown)),
            ])
        } else {
            Value::Null
        };
        components.push(json::obj([
            ("component", json::s(component)),
            ("operation_samples", Value::Int(operations)),
            ("decisions", Value::Int(decisions)),
            (
                "decisions_per_minute_milli",
                optional_int(
                    (operations > 0 && component == "kernel")
                        .then(|| decisions.saturating_mul(60000) / window),
                ),
            ),
            (
                "error_rate_basis_points",
                optional_int((operations > 0).then(|| failed.saturating_mul(10000) / operations)),
            ),
            ("timed_decisions", Value::Int(timed)),
            ("decision_p95_us", optional_int(latency)),
            ("broker_outcomes", outcomes),
            ("resource_samples", Value::Int(samples)),
            ("peak_rss_bytes", optional_int(rss)),
            ("peak_disk_bytes", optional_int(disk)),
        ]));
    }
    if !guard.still_valid() {
        return Err(Error::Unauthorized);
    }
    Ok(json::obj([
        ("best_effort", Value::Bool(true)),
        ("through", Value::Int(now)),
        ("window_seconds", Value::Int(window)),
        ("components", Value::Arr(components)),
    ]))
}

pub(super) fn warnings(
    observer: &Observer,
    scope: &Scope,
    guard: &dyn PinnedPrincipal,
    class: Option<&str>,
    after: Option<&str>,
    snapshot: Option<&str>,
) -> Result<Value> {
    let db = observer.open()?;
    let now = crate::source_lifecycle::local_time(guard)?;
    let subject = &guard.principal().subject;
    let mut classes = Vec::new();
    let mut expiry = i64::MAX;
    for category in CLASSES
        .into_iter()
        .filter(|v| class.is_none_or(|c| c == *v))
    {
        let has = |role| {
            guard
                .principal()
                .grants
                .iter()
                .any(|g| g.scope == *scope && g.role == role)
        };
        if (category == "stale_index" && !has(Role::KnowledgeCurator))
            || (category == "unknown_effect" && !has(Role::Viewer) && !has(Role::SecurityAuditor))
        {
            if class.is_some() {
                return Err(Error::NotFound);
            }
            continue;
        }
        type Head = (String, i64, Option<i64>, Option<String>);
        let head:Option<Head>=db.query_row("SELECT digest,valid_until,pending_count,installation FROM warning_snapshot
            WHERE tenant=? AND project=? AND subject=? AND class=? AND observed_at<=? AND ?<valid_until",
            params![scope.tenant,scope.project,subject,category,now,now],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))).optional().map_err(|_|Error::Unavailable)?;
        let mut result = Map::from([
            ("class".into(), json::s(category)),
            ("available".into(), Value::Bool(head.is_some())),
        ]);
        if let Some((digest, until, pending, installation)) = head {
            if category == "expiring_key"
                && !installation
                    .as_deref()
                    .is_some_and(|i| ids::is_id(i) && guard.installation_admin(scope, i))
            {
                if class.is_some() {
                    return Err(Error::NotFound);
                }
                continue;
            }
            if !ids::is_digest(&digest) {
                return Err(Error::Unavailable);
            }
            if snapshot.is_some_and(|s| s != digest) {
                return Err(Error::RevisionConflict);
            }
            expiry = expiry.min(until);
            if category == "pending_approval" {
                result.insert(
                    "count".into(),
                    Value::Int(pending.ok_or(Error::Unavailable)?),
                );
                result.insert("channel".into(), json::s("approval.channel"));
                classes.push(Value::Obj(result));
                continue;
            }
            let count:i64=db.query_row("SELECT count(*) FROM warning_item WHERE tenant=? AND project=? AND subject=? AND class=? AND snapshot=?",
                params![scope.tenant,scope.project,subject,category,digest],|r|r.get(0)).map_err(|_|Error::Unavailable)?;
            result.insert("count".into(), Value::Int(count));
            result.insert("snapshot".into(), json::s(&digest));
            if class.is_some() {
                let mut q=db.prepare("SELECT reference FROM warning_item WHERE tenant=? AND project=? AND subject=? AND class=? AND snapshot=? AND reference>? ORDER BY reference LIMIT 51").map_err(|_|Error::Unavailable)?;
                let mut rows = q
                    .query(params![
                        scope.tenant,
                        scope.project,
                        subject,
                        category,
                        digest,
                        after.unwrap_or("")
                    ])
                    .map_err(|_| Error::Unavailable)?;
                let mut items = Vec::new();
                while let Some(row) = rows.next().map_err(|_| Error::Unavailable)? {
                    let reference: String = row.get(0).map_err(|_| Error::Unavailable)?;
                    if !ids::is_id(&reference) && !ids::is_digest(&reference) {
                        return Err(Error::Unavailable);
                    }
                    items.push(json::s(&reference));
                }
                let more = items.len() > 50;
                items.truncate(50);
                result.insert(
                    "next_after".into(),
                    if more { items[49].clone() } else { Value::Null },
                );
                result.insert("items".into(), Value::Arr(items));
            }
        } else if snapshot.is_some() {
            return Err(Error::RevisionConflict);
        }
        classes.push(Value::Obj(result));
    }
    let at = crate::source_lifecycle::local_time(guard)?;
    if at < now || at >= expiry {
        return Err(Error::Unavailable);
    }
    Ok(json::obj([
        ("best_effort", Value::Bool(true)),
        ("observed_at", Value::Int(now)),
        ("classes", Value::Arr(classes)),
    ]))
}

pub(super) fn posture(
    observer: &Observer,
    scope: &Scope,
    guard: &dyn PinnedPrincipal,
    installation: &str,
    offset: i64,
    snapshot: Option<&str>,
) -> Result<Value> {
    let db = observer.open()?;
    let now = crate::source_lifecycle::local_time(guard)?;
    let mut report = Map::from([
        ("installation".into(), json::s(installation)),
        ("next_offset".into(), Value::Null),
        ("selected_profile".into(), Value::Null),
        ("unverified_items".into(), Value::Null),
        ("key_expiry".into(), Value::Null),
        ("open_risk_acceptances".into(), Value::Null),
        ("source_digest".into(), Value::Null),
        ("observed_at".into(), Value::Null),
    ]);
    let installed: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='security_posture')",
        [], |r| r.get(0)).map_err(|_| Error::Unavailable)?;
    if installed {
        type Head = (String, Option<String>, i64, i64, bool, bool, bool);
        let head: Option<Head> = db.query_row(
            "SELECT source_digest,selected_profile,observed_at,valid_until,unverified_known,keys_known,risks_known
             FROM security_posture WHERE tenant=? AND project=? AND installation=? AND observed_at<=? AND ?<valid_until",
            params![scope.tenant,scope.project,installation,now,now],
            |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?,r.get(5)?,r.get(6)?)))
            .optional().map_err(|_|Error::Unavailable)?;
        if let Some((digest, profile, at, until, unverified, keys, risks)) = head {
            if !ids::is_digest(&digest)
                || profile
                    .as_deref()
                    .is_some_and(|p| !matches!(p, "broker-enforced" | "hook-integrated/advisory"))
            {
                return Err(Error::Unavailable);
            }
            if snapshot.is_some_and(|s| s != digest) {
                return Err(Error::RevisionConflict);
            }
            report.insert("source_digest".into(), json::s(&digest));
            report.insert("observed_at".into(), Value::Int(at));
            report.insert(
                "selected_profile".into(),
                profile.as_deref().map_or(Value::Null, json::s),
            );
            for (category, available) in [
                ("unverified_items", unverified),
                ("key_expiry", keys),
                ("open_risk_acceptances", risks),
            ] {
                if !available {
                    continue;
                }
                let mut statement = db.prepare("SELECT reference,expires FROM security_posture_item
                    WHERE tenant=? AND project=? AND installation=? AND source_digest=? AND category=? ORDER BY reference LIMIT 65 OFFSET ?")
                    .map_err(|_|Error::Unavailable)?;
                let mut rows = statement
                    .query(params![
                        scope.tenant,
                        scope.project,
                        installation,
                        digest,
                        category,
                        offset
                    ])
                    .map_err(|_| Error::Unavailable)?;
                let mut items = Vec::new();
                while let Some(row) = rows.next().map_err(|_| Error::Unavailable)? {
                    if items.len() == 64 {
                        report.insert("next_offset".into(), Value::Int(offset + 64));
                        break;
                    }
                    let id: String = row.get(0).map_err(|_| Error::Unavailable)?;
                    let expires: Option<String> = row.get(1).map_err(|_| Error::Unavailable)?;
                    if category == "key_expiry" {
                        let Some((purpose, name)) = id.split_once('/') else {
                            return Err(Error::Unavailable);
                        };
                        let valid = matches!(
                            purpose,
                            "ingress" | "permit" | "acceptance-record" | "runner-attestation"
                        ) && !name.is_empty()
                            && id.len() <= 64
                            && name.bytes().all(|b| {
                                b.is_ascii_lowercase() || b.is_ascii_digit() || b"._-".contains(&b)
                            });
                        let expiry = expires
                            .filter(|s| writ_kernel::time::Timestamp::parse_strict(s).is_some())
                            .ok_or(Error::Unavailable)?;
                        if !valid {
                            return Err(Error::Unavailable);
                        }
                        items.push(json::obj([
                            ("key_id", json::s(&id)),
                            ("expires", json::s(&expiry)),
                        ]));
                    } else if expires.is_none()
                        && (ids::is_digest(&id)
                            || (id.len() <= 64
                                && id.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
                                && id
                                    .bytes()
                                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))))
                    {
                        items.push(json::s(&id));
                    } else {
                        return Err(Error::Unavailable);
                    }
                }
                report.insert(category.into(), Value::Arr(items));
            }
            let finished = crate::source_lifecycle::local_time(guard)?;
            if finished < now || finished >= until {
                return Err(Error::Unavailable);
            }
        }
    }
    if snapshot.is_some() && report.get("source_digest") == Some(&Value::Null) {
        return Err(Error::RevisionConflict);
    }
    if !guard.still_valid() {
        return Err(Error::Unauthorized);
    }
    Ok(Value::Obj(report))
}
