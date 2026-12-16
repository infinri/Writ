//! Server-rendered Control Center views of authorized, scoped management responses.
#[path = "operational_views.rs"]
mod operational;
use std::collections::BTreeMap;
use writ_kernel::json::Value;
use writ_policy_management_lab::{Error, ResponseV1, Result, Scope};

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;")
}

fn field<'a>(row: &'a Value, key: &str) -> Result<&'a Value> {
    row.get(key).ok_or(Error::Unavailable)
}
fn string<'a>(row: &'a Value, key: &str) -> Result<&'a str> {
    field(row, key)?.as_str().ok_or(Error::Unavailable)
}
fn value(row: &Value, key: &str) -> Result<String> {
    match field(row, key)? {
        Value::Str(s) => Ok(escape(s)),
        Value::Int(i) => Ok(i.to_string()),
        _ => Err(Error::Unavailable),
    }
}
fn array<'a>(row: &'a Value, key: &str) -> Result<&'a [Value]> {
    match field(row, key)? {
        Value::Arr(rows) => Ok(rows),
        _ => Err(Error::Unavailable),
    }
}
fn item(out: &mut String, label: &str, escaped_value: &str) {
    out.push_str(&format!("<dt>{label}</dt><dd>{escaped_value}</dd>"));
}

fn memory(out: &mut String, row: &Value) -> Result<()> {
    let source = field(row, "provenance")?;
    let consent = field(row, "consent")?;
    out.push_str("<dl>");
    if let Some(status) = row.get("review_status") {
        item(
            out,
            "Review status",
            status.as_str().ok_or(Error::Unavailable)?,
        );
    }
    if row.get("record_kind").is_some() {
        item(out, "Record type", &value(row, "record_kind")?);
        item(
            out,
            "Source-reported class",
            &value(row, "knowledge_class")?,
        );
        let capture = field(row, "capture")?;
        item(out, "Captured by", &value(capture, "actor")?);
        item(out, "Capture receipt", &value(capture, "operation_id")?);
    }
    if let Some(links) = row.get("evidence_links") {
        for digest in links.as_arr().ok_or(Error::Unavailable)? {
            item(
                out,
                "Cited evidence",
                &escape(digest.as_str().ok_or(Error::Unavailable)?),
            );
        }
    }
    item(out, "Revision", &value(row, "revision")?);
    item(out, "Source", &value(source, "source_id")?);
    item(out, "Evidence digest", &value(source, "evidence_sha256")?);
    item(
        out,
        "Observed at (Unix seconds)",
        &value(source, "observed_at")?,
    );
    let confidence = field(row, "confidence")?;
    if *confidence == Value::Null {
        item(out, "Confidence", "Unreported");
    } else {
        if field(confidence, "source")? != source {
            return Err(Error::Unavailable);
        }
        let Some(Value::Int(score @ 0..=10000)) = confidence.get("basis_points") else {
            return Err(Error::Unavailable);
        };
        item(
            out,
            "Source-reported confidence",
            &format!("{}.{:02}%", score / 100, score % 100),
        );
    }
    item(out, "Consent", &value(consent, "status")?);
    item(out, "Consent ID", &value(consent, "id")?);
    item(
        out,
        "Consent granted (Unix seconds)",
        &value(consent, "granted_at")?,
    );
    item(
        out,
        "Consent expires (Unix seconds)",
        &value(consent, "expires_at")?,
    );
    item(
        out,
        "Retained until (Unix seconds)",
        &value(row, "retained_until")?,
    );
    if let Some(parent) = row.get("supersedes") {
        item(
            out,
            "Supersedes",
            &format!(
                "{} revision {} ({})",
                value(parent, "memory_id")?,
                value(parent, "revision")?,
                value(parent, "evidence_sha256")?
            ),
        );
    }
    out.push_str("</dl>");
    Ok(())
}

fn memory_list(out: &mut String, data: &Value, inspect: bool) -> Result<()> {
    let rows = if inspect {
        let record = field(data, "memory")?;
        if *record == Value::Null {
            &[][..]
        } else {
            std::slice::from_ref(record)
        }
    } else {
        array(data, "memories")?
    };
    if rows.is_empty() {
        out.push_str("<p>No visible memories.</p>");
    }
    for row in rows {
        out.push_str(&format!(
            "<details><summary>{}</summary>",
            value(row, "id")?
        ));
        memory(out, row)?;
        out.push_str("</details>");
    }
    if !inspect {
        if let Some(next) = field(data, "next_after")?.as_str() {
            out.push_str(&format!(
                "<p>Next page cursor <code>{}</code>, authority revision {}.</p>",
                escape(next),
                value(field(data, "binding")?, "revision")?
            ));
        }
    }
    Ok(())
}

fn graph(out: &mut String, data: &Value) -> Result<()> {
    let nodes = array(data, "nodes")?;
    let edges = array(data, "edges")?;
    if nodes.is_empty() {
        out.push_str("<p>No visible neighborhood.</p>");
    }
    let mut indexes = BTreeMap::new();
    let mut outgoing = vec![Vec::new(); nodes.len()];
    for (index, node) in nodes.iter().enumerate() {
        if indexes.insert(string(node, "memory_id")?, index).is_some() {
            return Err(Error::Unavailable);
        }
    }
    for edge in edges {
        let source = *indexes
            .get(string(edge, "origin")?)
            .ok_or(Error::Unavailable)?;
        let target = *indexes
            .get(string(edge, "target")?)
            .ok_or(Error::Unavailable)?;
        outgoing[source].push((target, edge));
    }
    if field(data, "truncated")?
        .as_bool()
        .ok_or(Error::Unavailable)?
    {
        out.push_str(
            "<p>The traversal limit was reached. Additional relationships may be available.</p>",
        );
    }
    for (index, node) in nodes.iter().enumerate() {
        out.push_str(&format!("<article id=\"memory-{index}\"><h2>{}</h2><details><summary>Source, confidence and consent</summary>",value(node,"memory_id")?));
        memory(out, node)?;
        out.push_str("</details>");
        if !outgoing[index].is_empty() {
            out.push_str("<ul aria-label=\"Outgoing relationships\">");
            for (target, edge) in &outgoing[index] {
                out.push_str(&format!("<li>{} <a href=\"#memory-{target}\">{}</a> <details><summary>Relationship evidence</summary><dl>",
                    value(edge,"relation")?,value(edge,"target")?));
                item(out, "Source", &value(edge, "source_id")?);
                item(out, "Evidence digest", &value(edge, "evidence_sha256")?);
                item(
                    out,
                    "Observed at (Unix seconds)",
                    &value(edge, "observed_at")?,
                );
                out.push_str("</dl></details></li>");
            }
            out.push_str("</ul>");
        }
        out.push_str("</article>");
    }
    Ok(())
}

fn metadata(out: &mut String, fields: &Value) -> Result<()> {
    for (label, key) in [
        ("Title", "title"),
        ("Authority level", "authority_level"),
        ("Owner", "owner"),
    ] {
        item(out, label, &value(fields, key)?);
    }
    let tags = array(fields, "tags")?
        .iter()
        .map(|tag| tag.as_str().map(escape).ok_or(Error::Unavailable))
        .collect::<Result<Vec<_>>>()?;
    item(out, "Tags", &tags.join(", "));
    Ok(())
}

fn health(out: &mut String, data: &Value) -> Result<()> {
    let sections = field(data, "sections")?;
    for (key, label) in [
        ("conflicts", "Conflicting claims"),
        ("duplicates", "Duplicate chunks"),
        ("stale", "Stale sources"),
        ("index_failures", "Index failures"),
    ] {
        let Some(section) = sections.get(key) else {
            continue;
        };
        out.push_str(&format!(
            "<details id=\"health-{key}\"><summary>{label} ({})</summary>",
            value(section, "count")?
        ));
        for entry in array(section, "items")? {
            out.push_str("<dl>");
            for (name, attr) in [
                ("Source", "source"),
                ("Version", "source_version"),
                ("Job", "job"),
                ("File", "path"),
                ("Offset", "offset"),
                ("Bytes", "byte_count"),
                ("Content digest", "digest"),
                ("Occurrences", "occurrences"),
                ("Conflict", "conflict"),
                ("Revision", "revision"),
                ("First claim digest", "left_digest"),
                ("Second claim digest", "right_digest"),
                ("Recorded by", "subject"),
                ("Reason", "reason"),
                ("Observed at", "started"),
                ("Oldest allowed observation", "observed_from"),
                ("Error", "error"),
                ("Recorded at", "at"),
            ] {
                if entry.get(attr).is_some() {
                    item(out, name, &value(entry, attr)?);
                }
            }
            out.push_str("</dl>");
        }
        if let Some(offset) = field(section, "next_offset")?.as_int() {
            out.push_str(&format!(
                "<p>Next offset {offset}; use the selection for this class.</p>"
            ));
        }
        out.push_str("</details>");
    }
    Ok(())
}

fn import_origin(out: &mut String, origin: &Value) -> Result<()> {
    if *origin != Value::Null {
        for (label, key) in [
            ("Imported source", "source"),
            ("Source version", "source_version"),
            ("Import job", "job"),
            ("Importer", "importer"),
            ("File", "file"),
            ("File digest", "file_digest"),
            ("Byte offset", "offset"),
            ("Chunk digest", "chunk_digest"),
        ] {
            item(out, label, &value(origin, key)?);
        }
    }
    Ok(())
}

fn browse(out: &mut String, data: &Value) -> Result<()> {
    let documents = array(data, "documents")?;
    if documents.is_empty() {
        out.push_str("<p>No visible knowledge.</p>");
    }
    for document in documents {
        out.push_str(&format!("<article><h2>{}</h2>", value(document, "source")?));
        if let Some(excerpt) = field(document, "excerpt")?.as_str() {
            out.push_str(&format!("<p>{}</p>", escape(excerpt)));
        } else {
            out.push_str("<p>Binary evidence.</p>");
        }
        out.push_str("<details><summary>Source and evidence</summary><dl>");
        item(out, "Content digest", &value(document, "digest")?);
        item(
            out,
            "Observation time (Unix seconds)",
            &value(document, "observed_at")?,
        );
        item(out, "Payload bytes", &value(document, "payload_bytes")?);
        import_origin(out, field(document, "import_origin")?)?;
        if let Some(info) = document
            .get("source_metadata")
            .filter(|v| **v != Value::Null)
        {
            item(out, "Metadata revision", &value(info, "revision")?);
            metadata(out, field(info, "fields")?)?;
        }
        out.push_str("</dl></details></article>");
    }
    if let Some(after) = field(data, "next_after")?.as_str() {
        out.push_str(&format!(
            "<p>Next page cursor <code>{}</code>; selection <code>{}</code>.</p>",
            escape(after),
            value(data, "selection_digest")?
        ));
    }
    Ok(())
}

fn knowledge(out: &mut String, data: &Value, inspect: bool) -> Result<()> {
    let matches = array(data, "matches")?;
    if matches.is_empty() {
        out.push_str("<p>No matching evidence.</p>");
    } else {
        out.push_str("<ol aria-label=\"Ranked evidence\">");
        for hit in matches {
            out.push_str("<li>");
            if !inspect {
                out.push_str(&format!("<p>{}</p>", value(hit, "text")?));
            }
            out.push_str("<details><summary>Ranking and evidence</summary><dl>");
            item(out, "Evidence digest", &value(hit, "digest")?);
            if !inspect {
                import_origin(out, field(hit, "import_origin")?)?;
            }
            item(out, "Matched terms", &value(hit, "matched_terms")?);
            item(out, "Matched query weight", &value(hit, "matched_weight")?);
            item(out, "BM25 score (millionths)", &value(hit, "score_micros")?);
            out.push_str("</dl></details></li>");
        }
        out.push_str("</ol>");
    }
    out.push_str("<details><summary>Retrieval details</summary><dl>");
    item(out, "Generation", &value(data, "generation")?);
    item(out, "Policy digest", &value(data, "policy_digest")?);
    item(
        out,
        "Catalog checkpoint",
        &value(data, "checkpoint_digest")?,
    );
    if inspect {
        if let Some(reason) = field(data, "abstention")?.as_str() {
            item(out, "Abstention", &escape(reason));
        }
        if field(data, "eligible_candidates")? != &Value::Null {
            item(
                out,
                "Eligible candidates",
                &value(data, "eligible_candidates")?,
            );
        }
        for window in array(data, "source_windows")? {
            let authority = field(window, "authority_level")?
                .as_str()
                .map(escape)
                .unwrap_or_else(|| "Unreported".to_string());
            item(
                out,
                "Allowed source window",
                &format!(
                    "{} ({} to {}); authority level: {}",
                    value(window, "source")?,
                    value(window, "from")?,
                    value(window, "through")?,
                    authority
                ),
            );
        }
    }
    out.push_str("</dl></details>");
    if inspect {
        let candidates = array(data, "candidates")?;
        if !candidates.is_empty() {
            out.push_str("<h2>Eligible candidates</h2><ol>");
            for candidate in candidates {
                out.push_str(&format!(
                    "<li><strong>{}</strong><dl>",
                    value(candidate, "source")?
                ));
                item(out, "Evidence digest", &value(candidate, "digest")?);
                item(
                    out,
                    "Observation time (Unix seconds)",
                    &value(candidate, "observed_at")?,
                );
                item(out, "Payload bytes", &value(candidate, "payload_bytes")?);
                item(out, "Matched terms", &value(candidate, "matched_terms")?);
                item(
                    out,
                    "Matched query weight",
                    &value(candidate, "matched_weight")?,
                );
                item(
                    out,
                    "BM25 score (millionths)",
                    &value(candidate, "score_micros")?,
                );
                let selected = field(candidate, "selected")?
                    .as_bool()
                    .ok_or(Error::Unavailable)?;
                item(
                    out,
                    "Included in ranked results",
                    if selected { "Yes" } else { "No" },
                );
                out.push_str("</dl></li>");
            }
            out.push_str("</ol>");
        }
        if let Some(after) = field(data, "next_after")?.as_str() {
            out.push_str(&format!(
                "<p>Next candidate cursor <code>{}</code> and selection <code>{}</code>.</p>",
                escape(after),
                value(data, "selection_digest")?
            ));
        }
    }
    Ok(())
}

fn steward_preview(out: &mut String, data: &Value, operation: &str) -> Result<&'static str> {
    let (title, verb, impact) = match operation {
        "memory.archive" => ("Archive memory", "archive", "Exclude the current memory and incident relationships from advisory reads."),
        "memory.restore" => ("Restore archived memory", "restore", "Restore visibility while the source evidence, consent and retention are current."),
        "memory.delete" => ("Schedule memory deletion", "delete", "Exclude the memory immediately and start its seven-day undo window."),
        "memory.undo_delete" => ("Undo scheduled deletion", "undo delete", "Restore the prior visibility before the grace deadline if consent and retention still permit it."),
        "memory.finalize_delete" => ("Permanently delete memory", "permanently delete", "Remove stored lineage payloads and incident relationships. The removal history and reimport tombstone remain."),
        "memory.capture" => ("Capture project record", "capture", "Publish the consented project record with its observed source and evidence."),
        "memory.correct" => ("Correct memory", "correct", "Publish the independently admitted successor and supersede the current head."),
        _ => return Err(Error::InvalidRequest),
    };
    let memory = value(data, "memory_id")?;
    out.push_str(&format!("<p>{impact}</p><dl>"));
    item(out, "Memory", &memory);
    item(
        out,
        "Expected authority revision",
        &value(data, "expected_revision")?,
    );
    item(out, "Current head revision", &value(data, "head_revision")?);
    item(
        out,
        "Current evidence digest",
        &value(data, "evidence_sha256")?,
    );
    item(
        out,
        "Retained until (Unix seconds)",
        &value(data, "retained_until")?,
    );
    if operation == "memory.capture" {
        item(out, "Record type", &value(data, "record_kind")?);
        item(
            out,
            "Source-reported class",
            &value(data, "knowledge_class")?,
        );
        item(
            out,
            "Source",
            &value(field(data, "provenance")?, "source_id")?,
        );
        item(out, "Consent admission", &value(data, "admission_id")?);
        item(out, "Consent", &value(data, "consent_id")?);
    } else if operation == "memory.correct" {
        let source = field(data, "successor_evidence")?;
        item(out, "New revision", &value(data, "successor_revision")?);
        item(
            out,
            "New content digest",
            &value(data, "successor_content_sha256")?,
        );
        item(out, "New source", &value(source, "source_id")?);
        item(
            out,
            "New evidence digest",
            &value(source, "evidence_sha256")?,
        );
        item(
            out,
            "Observed at (Unix seconds)",
            &value(source, "observed_at")?,
        );
        item(out, "Consent admission", &value(data, "admission_id")?);
        item(out, "New consent", &value(data, "consent_id")?);
    } else if matches!(operation, "memory.archive" | "memory.restore") {
        item(out, "Source", &value(data, "source_id")?);
        item(out, "Consent", &value(data, "consent_id")?);
    } else {
        item(
            out,
            "Deletion eligible at (Unix seconds)",
            &value(data, "delete_after")?,
        );
        item(out, "Stored revisions", &value(data, "payload_revisions")?);
        item(
            out,
            "Incident relationships",
            &value(data, "incident_edges")?,
        );
    }
    out.push_str("</dl><h2>Confirm in the management command</h2>");
    out.push_str(&format!("<p>Use the reviewed revision and evidence bindings and type <code>{verb} {memory}</code> in the confirmation field.</p>"));
    Ok(title)
}

fn audit_event(out: &mut String, row: &Value) -> Result<()> {
    out.push_str(&format!(
        "<article><h2>{}</h2><dl>",
        value(row, "event_id")?
    ));
    for (key, label) in [
        ("sequence", "Sequence"),
        ("event_type", "Event type"),
        ("occurred_at", "Time"),
        ("trace_id", "Trace"),
        ("request_id", "Request"),
        ("principal_id", "Principal"),
        ("action_kind", "Action"),
        ("status", "Recorded status"),
        ("policy_version", "Policy version"),
    ] {
        if row.get(key).is_some() {
            item(out, label, &value(row, key)?);
        }
    }
    let explanation = field(row, "explanation")?
        .as_obj()
        .ok_or(Error::Unavailable)?;
    for (key, entry) in explanation {
        let label = escape(&key.replace('_', " "));
        let displayed = match entry {
            Value::Str(text) => escape(text),
            Value::Null => "Unknown".into(),
            entry => escape(&entry.to_json_text()),
        };
        item(out, &label, &displayed);
    }
    out.push_str("</dl></article>");
    Ok(())
}

fn render_criterion_claims(details: &mut String, data: &Value) -> Result<()> {
    if let Some(claims) = data
        .get("acceptance_record_claims")
        .filter(|v| v.as_obj().is_some())
    {
        details.push_str("<h2>Claims in the captured acceptance record</h2><dl>");
        item(details, "Policy", &value(claims, "policy_id")?);
        item(details, "Policy version", &value(claims, "policy_version")?);
        details.push_str("</dl>");
        for criterion in array(claims, "criteria")? {
            details.push_str(&format!(
                "<section><h3>{}</h3><dl>",
                value(criterion, "criterion_id")?
            ));
            for (key, label) in [
                ("required_class", "Reported class"),
                ("status", "Reported result"),
                ("evaluator_trust", "Claimed evaluator trust"),
                ("evaluator_id", "Evaluator"),
            ] {
                item(details, label, &value(criterion, key)?);
            }
            let mandatory = field(criterion, "mandatory")?
                .as_bool()
                .ok_or(Error::Unavailable)?;
            item(
                details,
                "Reported mandatory",
                if mandatory { "Yes" } else { "No" },
            );
            details.push_str("</dl></section>");
        }
    }
    Ok(())
}

fn audit_view(operation: &str, data: &Value) -> Result<(&'static str, String)> {
    let mut details = String::new();
    let title = match operation {
        "audit.export" | "audit.verify" => {
            details.push_str(&format!("<pre>{}</pre>", escape(&data.to_json_text())));
            "Scoped audit export"
        }
        "audit.transition_attempt" => {
            details.push_str("<dl>");
            for (key, label) in [
                ("workflow_id", "Workflow"),
                ("revision", "Observed workflow revision"),
                ("from_state", "Requested source state"),
                ("to_state", "Requested destination state"),
                ("request_id", "Request"),
                ("request_fingerprint", "Original request fingerprint"),
                ("record_id", "Presented acceptance record"),
                ("decision_status", "Recorded authorization decision"),
                ("decision_reason", "Decision reason"),
                ("refusal_code", "Broker refusal"),
                ("outcome", "Recorded attempt outcome"),
                ("archive_sha256", "Source archive"),
            ] {
                let v = field(data, key)?;
                item(
                    &mut details,
                    label,
                    &if v == &Value::Null {
                        "Unrecorded".into()
                    } else {
                        value(data, key)?
                    },
                );
            }
            let presented = field(data, "grant_presented")?
                .as_bool()
                .ok_or(Error::Unavailable)?;
            item(
                &mut details,
                "Grant presented",
                if presented { "Yes" } else { "No" },
            );
            details.push_str("</dl>");
            render_criterion_claims(&mut details, data)?;
            details.push_str("<p>A presented grant or acceptance record alone provides no evidence of grant consumption, human signoff or promotion.</p>");
            "Workflow transition attempt"
        }
        "audit.transition" => {
            details.push_str("<dl>");
            for (key, label) in [
                ("workflow_id", "Workflow"),
                ("cause", "Recorded action"),
                ("previous_state", "Previous state"),
                ("next_state", "Recorded state"),
                ("revision", "Revision"),
                ("receipt_id", "Promotion receipt"),
                ("consumed_record", "Consumed acceptance record"),
                ("fingerprint", "Original request fingerprint"),
                ("archive_sha256", "Source archive"),
            ] {
                let entry = field(data, key)?;
                let display = if entry == &Value::Null {
                    "Unrecorded".into()
                } else {
                    value(data, key)?
                };
                item(&mut details, label, &display);
            }
            details.push_str("</dl>");
            render_criterion_claims(&mut details, data)?;
            if let Some(proof) = data
                .get("consumed_evidence")
                .filter(|v| v.as_obj().is_some())
            {
                details.push_str("<h2>Evidence consumed with this promotion</h2>");
                if let Some(auth) = proof.get("authorization").filter(|a| a.as_obj().is_some()) {
                    details.push_str("<dl>");
                    item(
                        &mut details,
                        "Authorization policy",
                        &value(auth, "authorization_policy")?,
                    );
                    if let Some(grant) = auth.get("grant_sha256").and_then(Value::as_str) {
                        item(
                            &mut details,
                            "Required approval grant consumed (SHA-256)",
                            &escape(grant),
                        );
                    } else {
                        item(&mut details, "Decision", "Allowed without a grant");
                    }
                    details.push_str("</dl>");
                    for criterion in array(auth, "criteria")? {
                        details
                            .push_str(&format!("<h3>{}</h3><dl>", value(criterion, "criterion")?));
                        for (key, label) in [
                            ("evaluator", "Evaluator"),
                            ("evaluation", "Evaluation"),
                            ("trust", "Evaluator trust"),
                            ("reported_result", "Reported result"),
                        ] {
                            item(&mut details, label, &value(criterion, key)?);
                        }
                        item(
                            &mut details,
                            "Reported mandatory",
                            if field(criterion, "reported_mandatory")?.as_bool() == Some(true) {
                                "Yes"
                            } else {
                                "No"
                            },
                        );
                        if string(criterion, "trust")? == "MA" {
                            item(&mut details, "Assurance", "Model-assisted advice");
                        }
                        for (key, label) in [
                            ("attestation", "Consumed runner attestation"),
                            ("signoff", "Consumed human signoff"),
                        ] {
                            if let Some(id) = field(criterion, key)?.as_str() {
                                item(&mut details, label, &escape(id));
                            }
                        }
                        for d in array(criterion, "resolved_evidence")? {
                            item(
                                &mut details,
                                "Resolved evidence digest",
                                &escape(d.as_str().ok_or(Error::Unavailable)?),
                            );
                        }
                        details.push_str("</dl>");
                    }
                } else {
                    details.push_str("<p>The historical archive has no authorization or evaluator binding for this promotion.</p>");
                }
                let attestations = array(proof, "attestations")?;
                let signoffs = array(proof, "human_signoffs")?;
                details.push_str(&format!(
                    "<p>{} runner attestations · {} human signoffs</p><ul>",
                    attestations.len(),
                    signoffs.len()
                ));
                for id in attestations {
                    details.push_str(&format!(
                        "<li>Attestation {}</li>",
                        escape(id.as_str().ok_or(Error::Unavailable)?)
                    ));
                }
                for signoff in signoffs {
                    details.push_str(&format!(
                        "<li>Human signoff for {} · {}</li>",
                        value(signoff, "criterion")?,
                        value(signoff, "signoff")?
                    ));
                }
                details.push_str("</ul>");
            }
            if data
                .get("consumed_evidence")
                .and_then(|proof| proof.get("authorization"))
                .and_then(Value::as_obj)
                .is_none()
            {
                details.push_str("<p>Historical decision reasons and grant use require their original evidence.</p>");
            }
            details.push_str("<p>The workflow archive records the committed transition. A subsequent effect has its own decision and grant history.</p>");
            "Workflow transition"
        }
        "audit.explain" => {
            audit_event(&mut details, data)?;
            "Audit event"
        }
        "audit.search" | "audit.timeline" => {
            let events = array(data, "events")?;
            if events.is_empty() {
                details.push_str("<p>No matching events.</p>");
            }
            for event in events {
                audit_event(&mut details, event)?;
            }
            if let Some(next) = field(data, "next")?.as_int() {
                details.push_str(&format!("<p>Continue after sequence {next}.</p>"));
            }
            if operation == "audit.timeline" {
                "Event timeline"
            } else {
                "Audit search"
            }
        }
        _ => return Err(Error::InvalidRequest),
    };
    Ok((title, details))
}

fn draft_version(details: &mut String, version: writ_policy_management_lab::Version) {
    details.push_str("<dl>");
    item(details, "Draft", &escape(&version.draft.id));
    item(details, "Revision", &version.draft.revision.to_string());
    item(details, "Content digest", &escape(&version.digest));
    if let Some(source) = version.source {
        item(
            details,
            "Cloned from",
            &format!("{} revision {}", escape(&source.id), source.revision),
        );
    }
    details.push_str("</dl>");
}

fn draft_view(scope: &Scope, operation: &str, response: ResponseV1) -> Result<String> {
    let mut details = String::new();
    let title = match (operation, response) {
        ("draft.preview", ResponseV1::Mutation(receipt)) if receipt.audit_id.is_none() => {
            details.push_str(&format!("<p>Proposed revision {}.</p>", receipt.revision));
            "Policy draft preview"
        }
        ("draft.version", ResponseV1::Version(version)) => {
            draft_version(&mut details, version);
            "Policy draft"
        }
        ("draft.history", ResponseV1::History { versions, next }) => {
            if versions.is_empty() {
                details.push_str("<p>No matching versions.</p>");
            }
            for version in versions {
                draft_version(&mut details, version);
            }
            if let Some(next) = next {
                details.push_str(&format!("<p>Continue after revision {next}.</p>"));
            }
            "Policy draft history"
        }
        ("draft.validate", ResponseV1::Validation(result)) => {
            details.push_str("<dl>");
            for (key, label) in [
                ("compilable", "Compiles"),
                ("offline_proven", "Offline evidence verified"),
            ] {
                let yes = field(&result, key)?.as_bool().ok_or(Error::Unavailable)?;
                item(&mut details, label, if yes { "Yes" } else { "No" });
            }
            item(
                &mut details,
                "Deployed enforcement",
                &value(&result, "deployed_enforcement")?,
            );
            details.push_str("</dl>");
            for issue in array(&result, "diagnostics")? {
                details.push_str(&format!(
                    "<p>{} at <code>{}</code></p>",
                    value(issue, "code")?,
                    value(issue, "pointer")?
                ));
            }
            "Policy draft validation"
        }
        ("draft.simulate", ResponseV1::Simulation(result))
        | ("draft.compare", ResponseV1::Comparison(result)) => {
            if field(&result, "runtime_authority")?.as_bool() != Some(false) {
                return Err(Error::Unavailable);
            }
            if let Some(diff) = result.get("structure") {
                details.push_str(&format!(
                    "<h2>Policy differences</h2><pre>{}</pre>",
                    escape(&diff.to_json_text())
                ));
            }
            for row in array(&result, "cases")? {
                details.push_str(&format!("<article><h2>Case {}</h2>", value(row, "case")?));
                for (key, label) in [
                    ("decision", "Predicted decision"),
                    ("before", "Before"),
                    ("after", "After"),
                    ("changed", "Differences"),
                ] {
                    if let Some(val) = row.get(key) {
                        details.push_str(&format!(
                            "<h3>{label}</h3><pre>{}</pre>",
                            escape(&val.to_json_text())
                        ));
                    }
                }
                details.push_str("</article>");
            }
            if operation == "draft.simulate" {
                "Policy simulation"
            } else {
                "Policy comparison"
            }
        }
        _ => return Err(Error::InvalidRequest),
    };
    Ok(document(scope, title, "Offline draft", &details))
}

/// Render the authorized operation into a complete hybrid document. Callers supply
/// the same scope and operation returned by the decoded request's advisory_view.
pub fn render(scope: &Scope, operation: &str, response: ResponseV1) -> Result<String> {
    if let ResponseV1::Contract(data) = response {
        let mut details = String::new();
        let title = match operation {
            "contracts.browse" => {
                details.push_str("<ul>");
                for entry in array(&data, "contracts")? {
                    details.push_str(&format!(
                        "<li>{} {}</li>",
                        value(entry, "contract_id")?,
                        value(entry, "version")?
                    ));
                }
                details.push_str("</ul>");
                "Contract catalog"
            }
            "contracts.inspect" => {
                for entry in array(&data, "versions")? {
                    details.push_str(&format!(
                        "<h2>{} {}</h2><pre>{}</pre>",
                        value(entry, "contract_id")?,
                        value(entry, "version")?,
                        escape(&field(entry, "schema")?.to_json_text())
                    ));
                    if let Some(status) = entry.get("status").and_then(Value::as_str) {
                        details.push_str(&format!("<p>Status: {}</p>", escape(status)));
                    }
                    if let Some(deps) = entry.get("dependencies") {
                        details.push_str("<h3>Dependencies</h3>");
                        if deps == &Value::Null {
                            details.push_str("<p>Current dependency owner unavailable</p>");
                        } else {
                            details
                                .push_str(&format!("<pre>{}</pre>", escape(&deps.to_json_text())));
                        }
                    }
                }
                if let Some(history) = data
                    .get("history")
                    .and_then(Value::as_arr)
                    .filter(|v| !v.is_empty())
                {
                    details.push_str("<h3>Version history</h3><ol>");
                    for entry in history {
                        details.push_str(&format!(
                            "<li><pre>{}</pre></li>",
                            escape(&entry.to_json_text())
                        ));
                    }
                    details.push_str("</ol>");
                }
                "Contract schema and versions"
            }
            "contracts.preview" | "contracts.create-preview" | "contracts.recover" => {
                details.push_str(&format!("<pre>{}</pre>", escape(&data.to_json_text())));
                "Contract administration"
            }
            "contracts.validate-example" | "contracts.validate-schema" => {
                details.push_str(if field(&data, "valid")?.as_bool() == Some(true) {
                    "<p>Valid.</p>"
                } else {
                    "<p>Validation failed.</p>"
                });
                for diagnostic in array(&data, "diagnostics")? {
                    details.push_str(&format!(
                        "<pre>{}</pre>",
                        escape(&diagnostic.to_json_text())
                    ));
                }
                "Contract validation"
            }
            _ => return Err(Error::InvalidRequest),
        };
        return Ok(document(scope, title, "Source-owned schemas", &details));
    }
    if operation.starts_with("draft.") {
        return draft_view(scope, operation, response);
    }
    if let ResponseV1::Pack(data) = response {
        return Ok(document(
            scope,
            operation,
            "Recorded pack registry",
            &format!("<pre>{}</pre>", escape(&data.to_json_text())),
        ));
    }
    if let ResponseV1::Audit(data) = response {
        let (title, details) = audit_view(operation, &data)?;
        return Ok(document(scope, title, "Recorded events", &details));
    }
    let ResponseV1::Metadata(data) = response else {
        return Err(Error::Unavailable);
    };
    if operation == "approval.channel" {
        let port = field(&data, "port")?
            .as_int()
            .and_then(|n| u16::try_from(n).ok())
            .filter(|n| *n > 0)
            .ok_or(Error::Unavailable)?;
        let details = format!("<p><a rel=\"noreferrer\" href=\"http://localhost:{port}/\">Open approval sign-in</a></p>\
            <p>Sign in there with your passkey to review requests or revoke a grant. Each decision requires fresh verification.</p>");
        return Ok(document(scope, "Approvals", "Approval service", &details));
    }
    if matches!(operation, "control.diagnostics" | "integration.coverage") {
        return Ok(document(
            scope,
            operation,
            "Scoped result",
            &format!("<pre>{}</pre>", escape(&data.to_json_text())),
        ));
    }
    if operation == "control.posture" {
        return operational::posture(scope, &data);
    }
    if operation == "control.metrics" {
        return operational::metrics(scope, &data);
    }
    if operation == "control.warnings" {
        return operational::warnings(scope, &data);
    }
    if operation == "control.health" {
        let mut details = String::new();
        for row in array(&data, "components")? {
            details.push_str(&format!(
                "<section><h2>{}</h2><p>{}</p>",
                value(row, "component")?,
                value(row, "status")?
            ));
            if let Some(time) = field(row, "checked_at")?.as_int() {
                details.push_str(&format!("<p>Last check (Unix seconds) {time}</p>"));
            }
            details.push_str("</section>");
        }
        return Ok(document(
            scope,
            "Component health",
            "Current installation observations",
            &details,
        ));
    }
    if operation == "control.search" {
        let groups = field(&data, "groups")?.as_obj().ok_or(Error::Unavailable)?;
        let mut details = String::new();
        for (kind, group) in groups {
            details.push_str(&format!("<section><h2>{}</h2>", escape(kind)));
            if group.get("available").and_then(Value::as_bool) != Some(true) {
                details.push_str("<p>Source unavailable.</p>");
            } else {
                let hits = array(group, "matches")?;
                if hits.is_empty() {
                    details.push_str("<p>No matches.</p>");
                } else {
                    details.push_str("<ul>");
                    for hit in hits {
                        let values = hit
                            .as_obj()
                            .ok_or(Error::Unavailable)?
                            .values()
                            .map(|v| {
                                escape(
                                    v.as_str()
                                        .map(str::to_owned)
                                        .unwrap_or_else(|| v.to_json_text())
                                        .as_str(),
                                )
                            })
                            .collect::<Vec<_>>();
                        details.push_str(&format!("<li>{}</li>", values.join(" · ")));
                    }
                    details.push_str("</ul>");
                }
                if group.get("more").and_then(Value::as_bool) == Some(true) {
                    details.push_str("<p>More matches are available. Refine the search.</p>");
                }
            }
            details.push_str("</section>");
        }
        return Ok(document(
            scope,
            "Search Control Center",
            "Current scoped owners",
            &details,
        ));
    }
    let preview = data.get("preview").and_then(Value::as_bool) == Some(true);
    if operation == "identity.credential" {
        let mut details = String::from("<dl>");
        for (key, label) in [
            ("subject", "Account"),
            ("fingerprint", "Credential fingerprint"),
            ("purpose", "Purpose"),
            ("status", "Status"),
            ("created", "Created (Unix seconds)"),
            ("expires", "Expires (Unix seconds)"),
            ("last_used", "Last used (Unix seconds)"),
        ] {
            item(&mut details, label, &value(&data, key)?);
        }
        details.push_str("</dl>");
        return Ok(document(
            scope,
            "Current management credential",
            "Authenticated session",
            &details,
        ));
    }
    if operation == "identity.grant-history" {
        let page = field(&data, "page")?;
        if string(page, "tenant")? != scope.tenant || string(page, "project")? != scope.project {
            return Err(Error::Unavailable);
        }
        let mut details = format!("<p>Through sequence {}.</p><dl>", value(page, "through")?);
        item(&mut details, "Page digest", &value(&data, "page_digest")?);
        details.push_str("</dl>");
        let events = array(page, "events")?;
        if events.is_empty() {
            details.push_str("<p>No role changes in this range.</p>");
        }
        for event in events {
            details.push_str("<article><dl>");
            for (key, label) in [
                ("sequence", "Sequence"),
                ("at", "Time (Unix seconds)"),
                ("change", "Change"),
                ("subject", "Account"),
                ("role", "Role"),
            ] {
                item(&mut details, label, &value(event, key)?);
            }
            if event.get("installation").is_some() {
                item(&mut details, "Installation", &value(event, "installation")?);
            }
            details.push_str("</dl></article>");
        }
        if let Some(next) = field(page, "next_after")?.as_int() {
            details.push_str(&format!("<p>Continue after sequence {next}.</p>"));
        }
        return Ok(document(
            scope,
            "Role assignment history",
            "Credential owner audit",
            &details,
        ));
    }
    if !preview && data.get("advisory").and_then(Value::as_bool) != Some(true) {
        return Err(Error::Unavailable);
    }
    let binding = match operation {
        "memory.list" | "memory.inspect" => field(&data, "binding")?,
        _ => &data,
    };
    let owner = field(binding, "scope")?;
    if string(owner, "tenant")? != scope.tenant || string(owner, "project")? != scope.project {
        return Err(Error::Unavailable);
    }
    let mut details = String::new();
    let title = match operation {
        "admin.logging" => {
            details.push_str("<dl>");
            item(&mut details, "Installation", &value(&data, "installation")?);
            item(&mut details, "Component", &value(&data, "component")?);
            let current = field(&data, "configuration")?;
            for (name, key) in [
                ("Current level", "level"),
                ("Current sink", "sink"),
                ("Revision", "revision"),
            ] {
                item(&mut details, name, &value(current, key)?);
            }
            if preview {
                let proposed = field(&data, "proposed")?;
                item(&mut details, "Proposed level", &value(proposed, "level")?);
                item(&mut details, "Proposed sink", &value(proposed, "sink")?);
                item(
                    &mut details,
                    "Preview digest",
                    &value(&data, "preview_digest")?,
                );
            }
            item(
                &mut details,
                "Security audit",
                &value(&data, "security_audit")?,
            );
            details.push_str("</dl>");
            "Component logging"
        }
        "memory.receipt" => {
            let receipt = field(&data, "receipt")?;
            details.push_str("<dl>");
            for (name, key) in [
                ("Operation", "operation_id"),
                ("Committed revision", "committed_revision"),
                ("Request fingerprint", "fingerprint"),
            ] {
                item(&mut details, name, &value(receipt, key)?);
            }
            details.push_str("</dl>");
            "Memory operation receipt"
        }
        "memory.list" => {
            memory_list(&mut details, &data, false)?;
            "Memories"
        }
        "memory.inspect" => {
            memory_list(&mut details, &data, true)?;
            "Memory details"
        }
        "memory.graph" => {
            graph(&mut details, &data)?;
            "Memory neighborhood"
        }
        "knowledge.source.erasure_readback" => {
            details.push_str("<dl>");
            for (key, label) in [
                ("source", "Source"),
                ("purge_id", "Committed purge"),
                ("original_decision", "Original decision"),
                ("catalogs", "Verified catalog copies"),
                ("committed_at", "Committed (Unix seconds)"),
            ] {
                item(&mut details, label, &value(&data, key)?);
            }
            let graph = field(&data, "recall")?;
            for (key, label) in [
                ("graph_edges", "Remaining projected edges"),
                ("stored_edges", "Remaining stored edges"),
                ("reviewed_revisions", "Flagged dependent revisions"),
            ] {
                item(&mut details, label, &value(graph, key)?);
            }
            details.push_str("</dl>");
            "Source erasure readback"
        }
        "knowledge.source.deletion_audit" => {
            let receipt = field(&data, "receipt")?;
            details.push_str("<dl>");
            item(
                &mut details,
                "Verified receipt",
                &value(&data, "receipt_digest")?,
            );
            for (key, label) in [
                ("subject", "Curator"),
                ("source", "Source"),
                ("action", "Action"),
                ("statement", "Reviewed statement"),
                ("previous", "Preceding receipt"),
                ("happened", "Time (Unix seconds)"),
            ] {
                item(&mut details, label, &value(receipt, key)?);
            }
            if let Some(impact) = data.get("impact").filter(|v| **v != Value::Null) {
                item(
                    &mut details,
                    "Original source membership digest",
                    &value(impact, "source_members_digest")?,
                );
            }
            details.push_str("</dl>");
            "Verified source decision"
        }
        "knowledge.source.deletion_preview" => {
            details.push_str("<dl>");
            for (key, label) in [
                ("source", "Source"),
                ("operation", "Action"),
                ("statement", "Review digest"),
                ("confirmation", "Typed confirmation"),
            ] {
                item(&mut details, label, &value(&data, key)?);
            }
            let review = field(&data, "review")?;
            for (key, label) in [
                ("subject", "Curator"),
                ("policy", "Policy"),
                ("checkpoint", "Published checkpoint"),
                ("expected_deletion_revision", "Deletion revision"),
                ("undo_seconds", "Undo window (seconds)"),
            ] {
                item(&mut details, label, &value(review, key)?);
            }
            if let Some(impact) = review.get("impact").filter(|v| **v != Value::Null) {
                for (key, label) in [
                    ("chunks", "Affected chunks"),
                    ("registered_catalogs", "Registered catalogs"),
                    ("shared_chunks", "Shared chunks"),
                ] {
                    item(&mut details, label, &value(impact, key)?);
                }
            }
            details.push_str("</dl>");
            "Source deletion review"
        }
        "knowledge.source.delete_impact" => {
            details.push_str("<dl>");
            for (key, label) in [
                ("source", "Source"),
                ("chunks", "Distinct chunks"),
                ("shared_chunks", "Chunks with another source"),
                ("chunk_copies", "Retained chunk copies"),
                ("registered_catalogs", "Published and registered catalogs"),
                ("chunk_bytes", "Distinct chunk bytes"),
            ] {
                item(&mut details, label, &value(&data, key)?);
            }
            let recall = field(&data, "recall")?;
            for (key, label) in [
                ("graph_edges", "Affected projected relationships"),
                ("graph_endpoints", "Affected memory nodes"),
                ("stored_edges", "Affected stored relationships"),
                ("dependent_memories", "Dependent memories"),
                ("dependent_revisions", "Dependent memory revisions"),
                ("graph_digest", "Verified graph checkpoint"),
            ] {
                item(&mut details, label, &value(recall, key)?);
            }
            details.push_str("</dl><p>Deletion eligibility requires a current legal-hold and open-evidence check and fresh human authentication.</p>");
            "Knowledge source deletion impact"
        }
        "knowledge.source.inspect" | "knowledge.source.preview" | "knowledge.reindex.status" => {
            details.push_str("<dl>");
            for (key, label) in [
                ("source", "Source"),
                ("source_ref", "Observation source"),
                ("source_kind", "Source type"),
                ("action", "Operation"),
                ("state", "State"),
                ("revision", "Revision"),
                ("windows", "Published windows"),
                ("policy_digest", "Policy digest"),
                ("job", "Reindex job"),
                ("confirmation", "Typed confirmation"),
            ] {
                if data.get(key).is_some() {
                    item(&mut details, label, &value(&data, key)?);
                }
            }
            details.push_str("</dl>");
            "Knowledge source lifecycle"
        }
        "knowledge.health" => {
            health(&mut details, &data)?;
            "Knowledge health"
        }
        "knowledge.conflict.preview" => {
            details.push_str("<dl>");
            for (label, key) in [
                ("Action", "action"),
                ("First claim digest", "left_digest"),
                ("Second claim digest", "right_digest"),
                ("Reason", "reason"),
                ("Revision", "revision"),
            ] {
                item(&mut details, label, &value(&data, key)?);
            }
            details.push_str("</dl>");
            "Review claim conflict"
        }
        "knowledge.import.status" | "knowledge.import.preview" => {
            let job = field(&data, "job")?;
            details.push_str(&format!("<h2>{}</h2><dl>", value(job, "source")?));
            for (name, key) in [
                ("Version", "source_version"),
                ("Job", "job"),
                ("State", "state"),
                ("Revision", "revision"),
                ("Files received", "uploaded_files"),
                ("Expected files", "expected_files"),
                ("Bytes received", "uploaded_bytes"),
                ("Expected bytes", "expected_bytes"),
                ("Chunks", "chunks"),
            ] {
                item(&mut details, name, &value(job, key)?);
            }
            details.push_str("</dl>");
            if field(job, "result")? != &Value::Null {
                details.push_str(
                    "<p>The import is staged for independent retrieval policy admission.</p>",
                );
            }
            "Source import"
        }
        "knowledge.metadata.inspect" => {
            details.push_str(&format!("<h2>{}</h2><dl>", value(&data, "source")?));
            item(&mut details, "Revision", &value(&data, "revision")?);
            if *field(&data, "fields")? != Value::Null {
                metadata(&mut details, field(&data, "fields")?)?;
            }
            details.push_str("</dl>");
            "Source metadata"
        }
        "knowledge.metadata.edit" if preview => {
            details.push_str(&format!("<h2>{}</h2>", value(&data, "source")?));
            if *field(&data, "before")? != Value::Null {
                details.push_str("<h3>Current metadata</h3><dl>");
                metadata(&mut details, field(&data, "before")?)?;
                details.push_str("</dl>");
            }
            details.push_str("<h3>Proposed metadata</h3><dl>");
            metadata(&mut details, field(&data, "after")?)?;
            item(
                &mut details,
                "Proposed revision",
                &value(&data, "revision")?,
            );
            details.push_str("</dl>");
            if field(&data, "withdraws_source_window")?.as_bool() == Some(true) {
                details.push_str("<p>Retrieval will exclude this source until the policy owner reviews the authority level and republishes its source window.</p>");
            }
            "Edit source metadata"
        }
        "knowledge.provenance" => {
            let origins = array(&data, "provenance")?;
            if origins.is_empty() {
                details.push_str("<p>No recorded import provenance.</p>");
            }
            for origin in origins {
                details.push_str("<article><dl>");
                import_origin(&mut details, origin)?;
                details.push_str("</dl></article>");
            }
            if let Some(offset) = field(&data, "next_offset")?.as_int() {
                details.push_str(&format!(
                    "<p>Next offset {offset} and selection <code>{}</code>.</p>",
                    value(&data, "selection_digest")?
                ));
            }
            "Chunk provenance"
        }
        "knowledge.browse" => {
            browse(&mut details, &data)?;
            "Knowledge"
        }
        "knowledge.search" => {
            knowledge(&mut details, &data, false)?;
            "Knowledge search"
        }
        "knowledge.inspect" => {
            knowledge(&mut details, &data, true)?;
            "Retrieval inspection"
        }
        _ if preview => steward_preview(&mut details, &data, operation)?,
        _ => return Err(Error::InvalidRequest),
    };
    // The installed hybrid can serve its existing local stylesheet. The document
    // also works offline with browser-native disclosures and fragment navigation.
    let status = if preview {
        "Preview — awaiting confirmation"
    } else if operation == "memory.receipt" {
        "Committed operation"
    } else {
        "Advisory evidence"
    };
    Ok(document(scope, title, status, &details))
}

pub fn error_help_page() -> String {
    let mut details = String::new();
    for kind in writ_policy_management_lab::error_help::ERROR_KINDS {
        let help = kind.help();
        details.push_str(&format!(
            "<section id=\"{}\"><h2>{}</h2><p>{}</p><dl>",
            help.code,
            help.code,
            escape(help.message)
        ));
        item(&mut details, "Probable cause", &escape(help.cause));
        item(&mut details, "Recovery", &escape(help.recovery));
        details.push_str("</dl></section>");
    }
    page(
        "",
        "Management error help",
        "Management API version 1",
        &details,
    )
}

pub fn error_page(report: &[u8]) -> String {
    let response = writ_kernel::json::parse(report).ok();
    let error = response.as_ref().and_then(|r| r.get("error"));
    let code = error.and_then(|e| e.get("code")).and_then(Value::as_str);
    let help = writ_policy_management_lab::error_help::ERROR_KINDS
        .iter()
        .map(|kind| kind.help())
        .find(|help| Some(help.code) == code)
        .unwrap_or_else(|| Error::Unavailable.help());
    let mut details = String::from("<dl>");
    item(&mut details, "Error code", help.code);
    if let Some(pointer) = error
        .and_then(|e| e.get("pointer"))
        .and_then(Value::as_str)
        .filter(|p| !p.is_empty())
    {
        item(&mut details, "Request field", &escape(pointer));
    }
    details.push_str("</dl>");
    details.push_str(&format!(
        "<p><a href=\"#{}\">Help with this error</a></p><section id=\"{}\"><h2>Probable cause</h2><p>{}</p><h2>Recovery</h2><p>{}</p></section>",
        help.code, help.code, escape(help.cause), escape(help.recovery)
    ));
    page("", "Management request failed", help.message, &details)
}

fn document(scope: &Scope, title: &str, status: &str, details: &str) -> String {
    let scope = format!(
        "<p>Tenant {} · Project {}</p>",
        escape(&scope.tenant),
        escape(&scope.project)
    );
    page(&scope, title, status, details)
}

fn page(scope: &str, title: &str, status: &str, details: &str) -> String {
    format!(
        include_str!("../../ui_assets/control-center.html"),
        heading = title,
        status = status,
        navigation = "",
        script = "",
        security = r#"<meta name="referrer" content="no-referrer"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none'">"#,
        scope = scope,
        content = details,
    )
}

/// Render data already scoped and authorized inside the independent credential owner's transaction.
pub fn local_administration(scope: &Scope, operation: &str, data: &Value) -> Result<String> {
    if operation == "admin.recovery.inspect" {
        let record = field(data, "records")?;
        let mut details = String::from("<dl>");
        for (label, name) in [
            ("Backup generation", "generation"),
            ("Encrypted archive digest", "archive_sha256"),
            ("Verified stage receipt", "stage_sha256"),
            ("Grant history commitment", "sha256"),
            ("Grant history through sequence", "through"),
            ("Verified grant history events", "events"),
            (
                "Historical rows without installation identity",
                "installation_identity_unrecorded",
            ),
        ] {
            item(&mut details, label, &value(record, name)?);
        }
        details.push_str("</dl>");
        return Ok(document(
            scope,
            "Restore drill",
            "Offline store integrity and scoped grant audit continuity verified at the recorded recovery point",
            &details,
        ));
    }
    if operation == "admin.migration.inspect" {
        let plan = field(data, "records")?;
        let selection = field(plan, "selection")?;
        let mut details = String::from("<dl>");
        item(
            &mut details,
            "Rollback generation",
            &value(selection, "generation")?,
        );
        item(
            &mut details,
            "Verified rollback image",
            &value(plan, "rollback_image")?,
        );
        item(&mut details, "Proposed image", &value(plan, "candidate")?);
        let changes = array(plan, "statement_changes")?;
        item(
            &mut details,
            "Changed SQL statements",
            &changes.len().to_string(),
        );
        for change in changes {
            let description = format!(
                "{} {} {}",
                value(change, "action")?,
                value(change, "kind")?,
                value(change, "statement")?
            );
            item(&mut details, "Migration statement", &description);
        }
        if let Some(preview) = plan
            .get("data_preview")
            .filter(|value| **value != Value::Null)
        {
            item(
                &mut details,
                "Reviewed source records",
                &value(preview, "records")?,
            );
            item(
                &mut details,
                "Reviewed source relationships",
                &value(preview, "relationships")?,
            );
        }
        details.push_str(&format!("</dl><pre>{}</pre>", escape(&plan.to_json_text())));
        return Ok(document(
            scope,
            "Migration preview",
            "Prepared for installer review",
            &details,
        ));
    }
    Ok(document(
        scope,
        "Local administration",
        operation,
        &format!("<pre>{}</pre>", escape(&data.to_json_text())),
    ))
}
