//! OTLP/HTTP JSON view of the existing authenticated Control Center measurement window.
use serde_json::{json, Value};
use writ_policy_management_lab::{Error, Result, Scope};

pub(super) fn encode(response: &[u8], scope: &Scope) -> Result<Vec<u8>> {
    let response: Value = serde_json::from_slice(response).map_err(|_| Error::Unavailable)?;
    let report = &response["result"];
    let through = report["through"].as_u64().ok_or(Error::Unavailable)?;
    let time_ns = (u128::from(through) * 1_000_000_000).to_string();
    let components = report["components"].as_array().ok_or(Error::Unavailable)?;
    let mut metrics = Vec::new();
    // Rolling-window statistics are gauges. Absent measurements stay absent.
    for (field, unit) in [
        ("operation_samples", "{operation}"),
        ("decisions", "{decision}"),
        ("error_rate_basis_points", "{basis_point}"),
        ("decision_p95_us", "us"),
        ("peak_rss_bytes", "By"),
        ("peak_disk_bytes", "By"),
    ] {
        let mut points = Vec::new();
        for component in components {
            if let Some(value) = component[field].as_i64() {
                let name = component["component"].as_str().ok_or(Error::Unavailable)?;
                points.push(json!({
                    "attributes": [
                        {"key":"writ.component","value":{"stringValue":name}},
                        {"key":"writ.window.seconds","value":{"intValue":report["window_seconds"].as_u64().ok_or(Error::Unavailable)?.to_string()}}
                    ], "timeUnixNano": time_ns, "asInt": value.to_string()
                }));
            }
        }
        if !points.is_empty() {
            metrics.push(json!({"name": format!("writ.{field}"), "unit":unit, "gauge":{"dataPoints":points}}));
        }
    }
    serde_json::to_vec(&json!({"resourceMetrics":[{
        "resource":{"attributes":[
            {"key":"service.name","value":{"stringValue":"writ-manage-local"}},
            {"key":"tenant_id","value":{"stringValue":scope.tenant}},
            {"key":"project_id","value":{"stringValue":scope.project}}
        ]}, "scopeMetrics":[{"scope":{"name":"writ.operations"},"metrics":metrics}]
    }]}))
    .map_err(|_| Error::Unavailable)
}
