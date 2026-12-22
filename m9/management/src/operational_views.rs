use super::*;

fn warning_link(scope: &Scope, class: &str, snapshot: &str, after: &str) -> String {
    // All values are decoded scope labels, fixed classes, digests or restricted IDs.
    escape(&format!(
        "/view/warnings?tenant={}&project={}&class={class}&after={after}&snapshot={snapshot}",
        scope.tenant, scope.project
    ))
}

pub(super) fn warnings(scope: &Scope, data: &Value) -> Result<String> {
    let mut detail = String::new();
    for row in array(data, "classes")? {
        let class = string(row, "class")?;
        detail.push_str(&format!(
            "<section><h2>{}</h2>",
            escape(&class.replace('_', " "))
        ));
        if row.get("available") == Some(&Value::Bool(true)) {
            if class == "pending_approval" {
                let link = escape(&format!(
                    "/view/approvals?tenant={}&project={}",
                    scope.tenant, scope.project
                ));
                detail.push_str(&format!(
                    "<p><a href=\"{link}\">{} pending on approval channel</a></p></section>",
                    value(row, "count")?
                ));
                continue;
            }
            let snapshot = string(row, "snapshot")?;
            detail.push_str(&format!(
                "<p><a href=\"{}\">{} matching records</a></p>",
                warning_link(scope, class, snapshot, ""),
                value(row, "count")?
            ));
            if let Some(items) = row.get("items").and_then(Value::as_arr) {
                detail.push_str("<ul>");
                for id in items {
                    detail.push_str(&format!(
                        "<li>{}</li>",
                        escape(id.as_str().ok_or(Error::Unavailable)?)
                    ));
                }
                detail.push_str("</ul>");
                if let Some(after) = row.get("next_after").and_then(Value::as_str) {
                    detail.push_str(&format!(
                        "<a href=\"{}\">Next page</a>",
                        warning_link(scope, class, snapshot, after)
                    ));
                }
            }
        } else {
            detail.push_str("<p>Current source unavailable</p>");
        }
        detail.push_str("</section>");
    }
    Ok(document(
        scope,
        "Warnings and pending approvals",
        "Current scoped observations",
        &detail,
    ))
}

pub(super) fn metrics(scope: &Scope, data: &Value) -> Result<String> {
    let mut detail = format!(
        "<p>Observation window: {} seconds</p>",
        value(data, "window_seconds")?
    );
    for component in array(data, "components")? {
        detail.push_str(&format!(
            "<section><h2>{}</h2><dl>",
            value(component, "component")?
        ));
        for (key, label, scale) in [
            ("operation_samples", "Observed operations", 1),
            ("decisions_per_minute_milli", "Decisions per minute", 1000),
            ("error_rate_basis_points", "Error rate (%)", 100),
            ("decision_p95_us", "Decision p95 (µs)", 1),
            ("resource_samples", "Resource samples", 1),
            ("peak_rss_bytes", "Peak resident memory (bytes)", 1),
            ("peak_disk_bytes", "Peak disk usage (bytes)", 1),
        ] {
            let display = field(component, key)?.as_int().map_or_else(
                || "No measurement".into(),
                |v| {
                    if scale == 1 {
                        v.to_string()
                    } else {
                        format!("{:.3}", v as f64 / scale as f64)
                    }
                },
            );
            item(&mut detail, label, &display);
        }
        if let Some(v) = component
            .get("broker_outcomes")
            .filter(|v| v.as_obj().is_some())
        {
            for (key, label) in [
                ("observed_success", "Observed successes"),
                ("observed_failure", "Observed failures"),
                (
                    "unknown_reconcile",
                    "Unknown outcomes awaiting reconciliation",
                ),
            ] {
                item(&mut detail, label, &value(v, key)?);
            }
        }
        detail.push_str("</dl></section>");
    }
    Ok(document(
        scope,
        "Operational metrics",
        "Best-effort measurements",
        &detail,
    ))
}

pub(super) fn posture(scope: &Scope, data: &Value) -> Result<String> {
    let mut detail = String::from("<dl>");
    item(&mut detail, "Installation", &value(data, "installation")?);
    item(
        &mut detail,
        "Selected enforcement profile",
        field(data, "selected_profile")?
            .as_str()
            .unwrap_or("Current source unavailable"),
    );
    if let Some(at) = field(data, "observed_at")?.as_int() {
        item(&mut detail, "Observed at (Unix seconds)", &at.to_string());
    }
    detail.push_str("</dl>");
    for (key, label) in [
        ("unverified_items", "Unverified items"),
        ("key_expiry", "Key expiry"),
        ("open_risk_acceptances", "Open risk acceptances"),
    ] {
        detail.push_str(&format!("<section><h2>{label}</h2>"));
        match field(data, key)? {
            Value::Null => detail.push_str("<p>Current source unavailable</p>"),
            Value::Arr(items) if items.is_empty() => {
                detail.push_str("<p>No entries on this page</p>")
            }
            Value::Arr(items) => {
                detail.push_str("<ul>");
                for row in items {
                    if key == "key_expiry" {
                        detail.push_str(&format!(
                            "<li>{} expires {}</li>",
                            value(row, "key_id")?,
                            value(row, "expires")?
                        ));
                    } else {
                        detail.push_str(&format!(
                            "<li>{}</li>",
                            escape(row.as_str().ok_or(Error::Unavailable)?)
                        ));
                    }
                }
                detail.push_str("</ul>");
            }
            _ => return Err(Error::Unavailable),
        }
        detail.push_str("</section>");
    }
    if let Some(offset) = field(data, "next_offset")?.as_int() {
        let url = format!(
            "/view/posture?tenant={}&project={}&installation={}&offset={offset}&snapshot={}",
            scope.tenant,
            scope.project,
            string(data, "installation")?,
            string(data, "source_digest")?
        );
        detail.push_str(&format!(
            "<a href=\"{}\">Next posture records</a>",
            escape(&url)
        ));
    }
    Ok(document(
        scope,
        "Security posture",
        "Installation observations",
        &detail,
    ))
}
