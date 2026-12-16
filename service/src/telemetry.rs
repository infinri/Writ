//! Best-effort OTLP/HTTP JSON export to an installation-controlled Unix socket.
//! The execution and socket-serving threads only enqueue bounded observations.
use std::io::{self, Write};
use std::os::unix::{
    fs::{FileTypeExt, MetadataExt},
    net::UnixStream,
};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use writ_broker::diagnostics::Stage;
use writ_broker::writ_kernel::json::{self, Digest, Value};

use crate::seal::ConnectionIdentity;

const SOCKET: &str = "/run/writ-telemetry/otlp.sock";
static ATTEMPT: AtomicU64 = AtomicU64::new(1);

#[derive(Clone)]
pub(super) struct Exporter(SyncSender<Batch>);

impl Exporter {
    pub(super) fn configured() -> Option<Self> {
        if std::env::var_os("WRIT_OTLP_LOCAL").as_deref() != Some(std::ffi::OsStr::new("1")) {
            return None;
        }
        let (tx, rx) = sync_channel::<Batch>(32);
        thread::Builder::new()
            .name("writ-otlp".into())
            .spawn(move || {
                for batch in rx {
                    // The fixed directory must be created and controlled by the installer.
                    // An absent or unhealthy collector drops telemetry only.
                    let parent = Path::new("/run/writ-telemetry");
                    let trusted = std::fs::symlink_metadata(parent)
                        .is_ok_and(|m| m.is_dir() && m.uid() == 0 && m.mode() & 0o022 == 0)
                        && std::fs::symlink_metadata(SOCKET)
                            .is_ok_and(|m| m.file_type().is_socket());
                    if trusted {
                        if let Ok(stream) = writ_hostsys::sock::try_connect_unix(Path::new(SOCKET))
                        {
                            let _ = send(stream, &batch);
                        }
                    }
                }
            })
            .ok()?;
        Some(Self(tx))
    }
}

struct Context {
    exporter: Exporter,
    trace: String,
    root: String,
    tenant: String,
    project: String,
    request: Option<String>,
    resource: Option<String>,
    start: Instant,
    wall: Duration,
}

#[derive(Clone)]
pub(super) struct Trace(Arc<Context>);

struct Batch {
    context: Trace,
    stages: Vec<Stage>,
    response: Option<Instant>,
}

fn hash(fields: &[&str]) -> Digest {
    // Input fields cannot collide across boundaries, even with embedded separators.
    let mut bytes = Vec::new();
    for field in fields {
        bytes.extend_from_slice(&(field.len() as u64).to_be_bytes());
        bytes.extend_from_slice(field.as_bytes());
    }
    Digest::of_bytes(&bytes)
}

impl Trace {
    pub(super) fn begin(
        exporter: &Exporter,
        identity: &ConnectionIdentity,
        proposal: &Value,
    ) -> Option<Self> {
        let wall = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
        let start = Instant::now();
        let tenant = &identity.binding.tenant_id;
        let project = &identity.binding.project_id;
        let attempt = ATTEMPT.fetch_add(1, Ordering::Relaxed).to_string();
        let root = hash(&[&identity.session_id, &attempt]);
        let id = |key| {
            proposal
                .get(key)
                .and_then(Value::as_str)
                .filter(|id| !id.is_empty() && id.len() <= 512 && id.chars().count() <= 128)
        };
        let trace = hash(&[tenant, project, id("trace_id").unwrap_or(root.hex())]);
        let request = id("request_id").map(|id| hash(&[tenant, project, id]).to_string());
        let resource = proposal
            .get("action")
            .and_then(|a| a.get("resource"))
            .and_then(|r| r.get("canonical_resource_id"))
            .and_then(Value::as_str)
            .filter(|r| r.len() <= 1024)
            .map(|r| hash(&[tenant, project, r]).to_string());
        Some(Self(Arc::new(Context {
            exporter: exporter.clone(),
            trace: trace.hex()[..32].into(),
            root: root.hex()[..16].into(),
            tenant: tenant.clone(),
            project: project.clone(),
            request,
            resource,
            start,
            wall,
        })))
    }

    pub(super) fn stages(&self, stages: Vec<Stage>) {
        let _ = self.0.exporter.0.try_send(Batch {
            context: self.clone(),
            stages,
            response: None,
        });
    }

    pub(super) fn response(&self, start: Instant, written: bool) {
        let name = if written {
            "host.response_sent"
        } else {
            "host.response_write_failed"
        };
        let end = Instant::now();
        let stage = Stage {
            name,
            start,
            end,
            decision: None,
        };
        let _ = self.0.exporter.0.try_send(Batch {
            context: self.clone(),
            stages: vec![stage],
            response: Some(end),
        });
    }
}

fn attr(name: &str, value: &str) -> Value {
    json::obj([
        ("key", json::s(name)),
        ("value", json::obj([("stringValue", json::s(value))])),
    ])
}

fn document(batch: &Batch) -> Value {
    let c = &batch.context.0;
    let at = |instant: Instant| {
        json::s(
            &(c.wall + instant.saturating_duration_since(c.start))
                .as_nanos()
                .to_string(),
        )
    };
    let span = |name: &str, start, end, root, attrs: Vec<Value>, ordinal: usize| {
        let id = hash(&[&c.root, name, &ordinal.to_string()]);
        let mut fields = json::Map::from([
            ("traceId".into(), json::s(&c.trace)),
            (
                "spanId".into(),
                json::s(if root { &c.root } else { &id.hex()[..16] }),
            ),
            ("name".into(), json::s(name)),
            ("kind".into(), Value::Int(if root { 2 } else { 1 })),
            ("startTimeUnixNano".into(), at(start)),
            ("endTimeUnixNano".into(), at(end)),
            ("attributes".into(), Value::Arr(attrs)),
        ]);
        if !root {
            fields.insert("parentSpanId".into(), json::s(&c.root));
        }
        Value::Obj(fields)
    };
    let mut spans = Vec::new();
    for (ordinal, stage) in batch.stages.iter().enumerate() {
        let mut attrs = Vec::new();
        if let Some(decision) = &stage.decision {
            attrs.push(attr("request.fingerprint", &decision.request_fingerprint));
            attrs.push(attr("decision.status", decision.status));
            attrs.push(attr("policy_sha", &decision.policy_sha));
            attrs.push(attr("state_revision", &decision.revision.to_string()));
            attrs.push(json::obj([
                ("key", json::s("rule_ids")),
                (
                    "value",
                    json::obj([(
                        "arrayValue",
                        json::obj([(
                            "values",
                            Value::Arr(
                                decision
                                    .rule_ids
                                    .iter()
                                    .map(|id| json::obj([("stringValue", json::s(id))]))
                                    .collect(),
                            ),
                        )]),
                    )]),
                ),
            ]));
        }
        // This stage is emitted only after validating and sealing the runner route.
        if stage.name == "adapter.normalized" {
            attrs.push(attr("action.kind", writ_broker::runner::RUNNER_EFFECT_KIND));
        }
        spans.push(span(
            stage.name,
            stage.start,
            stage.end,
            false,
            attrs,
            ordinal,
        ));
    }
    if let Some(end) = batch.response {
        let mut attrs = vec![attr("tenant_id", &c.tenant), attr("project_id", &c.project)];
        if let Some(id) = &c.request {
            attrs.push(attr("request_id.hash", id));
        }
        if let Some(id) = &c.resource {
            attrs.push(attr("resource.hash", id));
        }
        spans.push(span(
            "host_event_received",
            c.start,
            c.start,
            false,
            Vec::new(),
            0,
        ));
        spans.push(span("host.effect.request", c.start, end, true, attrs, 0));
    }
    let scope = json::obj([
        ("scope", json::obj([("name", json::s("writ.service"))])),
        ("spans", Value::Arr(spans)),
    ]);
    let resource = json::obj([(
        "attributes",
        Value::Arr(vec![attr("service.name", "writ-serviced")]),
    )]);
    json::obj([(
        "resourceSpans",
        Value::Arr(vec![json::obj([
            ("resource", resource),
            ("scopeSpans", Value::Arr(vec![scope])),
        ])]),
    )])
}

fn send(mut stream: UnixStream, batch: &Batch) -> io::Result<()> {
    let body = json::canonical(&document(batch)).map_err(io::Error::other)?;
    stream.set_nonblocking(false)?;
    stream.set_write_timeout(Some(Duration::from_millis(250)))?;
    write!(stream, "POST /v1/traces HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}", body.len(), body)
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;
    use crate::config::HostBinding;
    use std::io::Read;
    use writ_broker::keys::KeyId;

    #[test]
    fn exports_scoped_otlp_json_without_host_payload_or_authority() {
        let (tx, rx) = sync_channel(1);
        let exporter = Exporter(tx);
        let mut identity = ConnectionIdentity {
            os_principal: "uid:1000".into(),
            session_id: "sess-random".into(),
            binding: HostBinding {
                uid: 1000,
                tenant_id: "tenant".into(),
                project_id: "project".into(),
                principal_id: "operator".into(),
                roles: vec![],
                adapter_id: "adapter".into(),
                ingress_key_id: KeyId::parse("ingress/test").unwrap(),
            },
        };
        let request = json::parse(br#"{"trace_id":"Trace.Secret:Z","request_id":"sensitive-id","action":{"resource":{"canonical_resource_id":"private-file"}}}"#).unwrap();
        let trace = Trace::begin(&exporter, &identity, &request).unwrap();
        let repeated = Trace::begin(&exporter, &identity, &request).unwrap();
        assert_eq!(trace.0.trace, repeated.0.trace);
        assert_ne!(trace.0.root, repeated.0.root);
        identity.binding.project_id = "other".into();
        assert_ne!(
            trace.0.trace,
            Trace::begin(&exporter, &identity, &request)
                .unwrap()
                .0
                .trace
        );
        trace.response(Instant::now(), true);
        trace.response(Instant::now(), false); // full queue is lossy
        let batch = rx.try_recv().unwrap();
        assert!(rx.try_recv().is_err());
        let (sender, mut receiver) = UnixStream::pair().unwrap();
        send(sender, &batch).unwrap();
        let mut wire = String::new();
        receiver.read_to_string(&mut wire).unwrap();
        let (headers, body) = wire.split_once("\r\n\r\n").unwrap();
        assert!(headers.starts_with("POST /v1/traces HTTP/1.1\r\n"));
        assert!(headers.contains(&format!("Content-Length: {}", body.len())));
        for secret in [
            "Trace.Secret:Z",
            "sensitive-id",
            "private-file",
            "ingress/test",
            "operator",
        ] {
            assert!(!body.contains(secret));
        }
        let doc = json::parse(body.as_bytes()).unwrap();
        let resource = &doc.get("resourceSpans").unwrap().as_arr().unwrap()[0];
        let scope = &resource.get("scopeSpans").unwrap().as_arr().unwrap()[0];
        let spans = scope.get("spans").unwrap().as_arr().unwrap();
        assert_eq!(spans.len(), 3);
        assert_eq!(
            spans[0].get("name").unwrap().as_str(),
            Some("host.response_sent")
        );
        assert_eq!(spans[0].get("parentSpanId"), spans[2].get("spanId"));
        assert_eq!(spans[0].get("traceId"), spans[2].get("traceId"));
        assert_eq!(trace.0.trace.len(), 32);
        assert_eq!(trace.0.root.len(), 16);
        drop(rx);
        trace.response(Instant::now(), false); // unavailable exporter
    }
}
