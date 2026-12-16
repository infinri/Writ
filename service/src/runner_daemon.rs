//! Production runner inputs and the daemon's single broker worker.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, SyncSender};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use writ_broker::effects::{EffectAdapter, EffectEvidence, EffectResult, Verify};
use writ_broker::execute::Executed;
use writ_broker::grants::Replay;
use writ_broker::policy::{ActivePolicy, PolicyState};
use writ_broker::refusal::Refusal;
use writ_broker::runner::{Limits, RUNNER_EFFECT_KIND};
use writ_broker::store::TxFailure;
use writ_broker::writ_kernel::ids::{is_id, is_name};
use writ_broker::writ_kernel::json::{self, Value};
use writ_broker::writ_kernel::policy::load_bundle;
use writ_containment::client::ClientConfig;
use writ_containment::protocol::{Hello, JobLimits, BUILD_RELEASE};

use crate::config::ServiceConfig;
use crate::launcher_runner::{with_broker, LauncherBrokerConfig, LauncherBrokerState};
use crate::runner_inputs::read_operator_file;
use crate::seal::{self, ConnectionIdentity};
use crate::{generic, refused, InFlight, Lifecycle, Service, StartError, SERVICE_STOPPING};

const HELLO_DEADLINE: Duration = Duration::from_secs(2);
const EXIT_SLACK: Duration = Duration::from_secs(3);

fn runner_store(config: &ServiceConfig) -> Result<PathBuf, StartError> {
    let store = config.ledger.with_file_name("runner.db");
    if store == config.ledger || store == config.snapshots {
        return Err(StartError::RunnerConfig);
    }
    Ok(store)
}

pub(super) fn initial_store(config: &ServiceConfig) -> Result<Option<PathBuf>, StartError> {
    config
        .runner
        .as_deref()
        .map(|path| {
            Settings::load(config, path)
                .map(|settings| settings.store)
                .ok_or(StartError::RunnerConfig)
        })
        .transpose()
}

pub(super) struct Settings {
    store: PathBuf,
    pub(super) policy: ActivePolicy,
    client: ClientConfig,
    limits: Limits,
    freshness: Duration,
}

impl Settings {
    pub(super) fn load(config: &ServiceConfig, path: &Path) -> Option<Self> {
        let bytes = read_operator_file(path, 1024 * 1024)?;
        let value = json::parse(&bytes).ok()?;
        Self::parse(config, &value)
    }

    fn parse(config: &ServiceConfig, value: &Value) -> Option<Self> {
        if value.as_obj()?.len() != 6 || value.get("contract")?.as_str()? != "writ-service-runner/1"
        {
            return None;
        }
        let policy =
            ActivePolicy::new(PolicyState::loaded(load_bundle(value.get("policy")?).ok()?));
        let hello = json::canonical(value.get("pinned_hello")?).ok()?;
        let pinned = Hello::parse(hello.as_bytes())?;
        let profile = value.get("runtime_profile")?.as_str()?;
        if pinned.build != BUILD_RELEASE || !valid_pins(&pinned, profile) {
            return None;
        }
        let limits = JobLimits::from_value(value.get("limits")?)?;
        let wall_time = Duration::from_millis(limits.wall_time_ms);
        if wall_time + HELLO_DEADLINE + EXIT_SLACK
            >= Duration::from_secs(config.limits.request_seconds)
        {
            return None;
        }
        let freshness = value.get("freshness_seconds")?.as_int()?;
        if !(1..=86_400).contains(&freshness) {
            return None;
        }
        Some(Self {
            store: runner_store(config).ok()?,
            policy,
            client: ClientConfig {
                socket: "/run/writ-launcher/launch.sock".into(),
                launcher_uid: 0,
                run_root: config.sweep.as_ref()?.run_root.clone(),
                runtime_profile: profile.to_owned(),
                pinned,
                limits,
                hello_deadline: HELLO_DEADLINE,
                slack: EXIT_SLACK,
            },
            limits: Limits {
                wall_time,
                max_output_bytes: usize::try_from(limits.output_max_bytes).ok()?,
            },
            freshness: Duration::from_secs(u64::try_from(freshness).ok()?),
        })
    }
}

fn valid_pins(hello: &Hello, profile: &str) -> bool {
    let digest = |text: &str| {
        text.strip_prefix("sha256:").is_some_and(|hex| {
            hex.len() == 64
                && hex
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
    };
    [
        &hello.launcher_digest,
        &hello.exec_digest,
        &hello.bwrap_digest,
        &hello.bwrap_profile_digest,
        &hello.apparmor_profile_digest,
        &hello.maxima_digest,
    ]
    .into_iter()
    .all(|pin| digest(pin))
        && hello.runtime_profile(profile).is_some()
        && hello
            .runtime_profiles
            .iter()
            .enumerate()
            .all(|(index, (name, pin))| {
                is_name(name)
                    && digest(pin)
                    && !hello.runtime_profiles[..index]
                        .iter()
                        .any(|(id, _)| id == name)
            })
}

// This service deploys only the runner route. It has no other effect store or
// adapter evidence to contribute to reconciliation.
pub(super) struct RunnerOnly;

impl EffectAdapter for RunnerOnly {
    fn apply(&self, _: &mut Verify<'_>) -> Result<Result<EffectResult, Refusal>, TxFailure> {
        Ok(Err(Refusal::RequestScopeMismatch))
    }

    fn inspect(
        &self,
        _: &mut Verify<'_>,
    ) -> Result<Result<Option<EffectEvidence>, Refusal>, TxFailure> {
        Ok(Err(Refusal::RequestScopeMismatch))
    }

    fn evidence(&self, _: &str) -> Result<Option<EffectEvidence>, TxFailure> {
        Ok(None)
    }
}

struct Work {
    trace: Option<crate::telemetry::Trace>,
    identity: ConnectionIdentity,
    proposal: Value,
    reply: SyncSender<Value>,
    _in_flight: InFlight,
    deadline: Instant,
}

#[derive(Clone)]
pub(super) struct Dispatch(SyncSender<Work>, Option<crate::telemetry::Exporter>);

impl Dispatch {
    pub(super) fn trace(
        &self,
        identity: &ConnectionIdentity,
        proposal: &Value,
    ) -> Option<crate::telemetry::Trace> {
        crate::telemetry::Trace::begin(self.1.as_ref()?, identity, proposal)
    }

    pub(super) fn request(
        &self,
        lifecycle: &Arc<Lifecycle>,
        identity: &ConnectionIdentity,
        proposal: Value,
        timeout: Duration,
        trace: Option<crate::telemetry::Trace>,
    ) -> Value {
        let Some(in_flight) = lifecycle.enter() else {
            return refused(SERVICE_STOPPING);
        };
        let (reply, response) = mpsc::sync_channel(1);
        let work = Work {
            trace,
            identity: identity.clone(),
            proposal,
            reply,
            _in_flight: in_flight,
            deadline: Instant::now() + timeout,
        };
        if self.0.try_send(work).is_err() {
            return generic();
        }
        response.recv_timeout(timeout).unwrap_or_else(|_| generic())
    }
}

pub(super) fn start(
    service: &Arc<Service>,
    state: &Arc<LauncherBrokerState>,
    lifecycle: &Arc<Lifecycle>,
    jobs: &Arc<AtomicBool>,
    path: &Path,
) -> Result<(Dispatch, JoinHandle<()>), StartError> {
    let settings = Settings::load(&service.config, path).ok_or(StartError::RunnerConfig)?;
    let service = Arc::clone(service);
    let state = Arc::clone(state);
    let lifecycle = Arc::clone(lifecycle);
    let jobs = Arc::clone(jobs);
    let (dispatch, requests) = mpsc::sync_channel::<Work>(1);
    let (started, startup) = mpsc::sync_channel(1);
    let worker = thread::Builder::new()
        .name("writ-runner".into())
        .spawn(move || {
            let inputs = LauncherBrokerConfig {
                runner_store: &settings.store,
                client: settings.client,
                limits: settings.limits,
                freshness: settings.freshness,
                policy: &settings.policy,
                primary: &RunnerOnly,
                fs_roots: &[],
            };
            let result = with_broker(&service, &state, &lifecycle, &jobs, inputs, |broker| {
                if started.send(Ok(())).is_err() {
                    return;
                }
                for request in requests {
                    let reply = if jobs.load(Ordering::Acquire) {
                        refused(SERVICE_STOPPING)
                    } else if state.available(&service) && Instant::now() < request.deadline {
                        let call = || {
                            execute(
                                &service,
                                broker,
                                &request.identity,
                                &request.proposal,
                                request.trace.as_ref(),
                            )
                        };
                        if let Some(trace) = &request.trace {
                            let (reply, stages) = writ_broker::diagnostics::collect(call);
                            trace.stages(stages);
                            reply
                        } else {
                            call()
                        }
                    } else {
                        generic()
                    };
                    let _ = request.reply.send(reply);
                }
            });
            if let Err(error) = result {
                let _ = started.send(Err(error));
            }
        })
        .map_err(|_| StartError::RunnerOwned)?;
    match startup.recv() {
        Ok(Ok(())) => Ok((
            Dispatch(dispatch, crate::telemetry::Exporter::configured()),
            worker,
        )),
        error => {
            let _ = worker.join();
            Err(error
                .ok()
                .and_then(Result::err)
                .unwrap_or(StartError::RunnerOwned))
        }
    }
}

fn execute(
    service: &Service,
    broker: &crate::launcher_runner::LauncherBroker<'_>,
    identity: &ConnectionIdentity,
    proposal: &Value,
    trace: Option<&crate::telemetry::Trace>,
) -> Value {
    let normalizing = trace.map(|_| Instant::now());
    if !runner_proposal(identity, proposal) {
        return generic();
    }
    let Some(now) = service.now() else {
        return refused(Refusal::TimeUnavailable.external_code());
    };
    let verified = match seal::seal(
        identity,
        proposal,
        &service.keys,
        service.ledger.as_ref(),
        now,
    ) {
        Ok(sealed) => sealed.verified,
        Err(error) => return refused(error.external_code()),
    };
    if let (Some(trace), Some(start)) = (trace, normalizing) {
        trace.stages(vec![writ_broker::diagnostics::Stage {
            name: "adapter.normalized",
            start,
            end: Instant::now(),
            decision: None,
        }]);
    }
    let (result, replayed) = match broker.execute_from_ledger(&verified, None).result {
        Ok(Executed::EffectCompleted) => ("effect_completed", false),
        Ok(Executed::EffectFailed) => ("effect_failed", false),
        Ok(Executed::Replayed(Replay::EffectCompleted)) => ("effect_completed", true),
        Ok(Executed::Replayed(Replay::EffectFailed)) => ("effect_failed", true),
        Err(error) => return refused(error.external_code()),
    };
    json::obj([
        ("ok", Value::Bool(true)),
        ("result", json::s(result)),
        ("replayed", Value::Bool(replayed)),
    ])
}

fn runner_proposal(identity: &ConnectionIdentity, proposal: &Value) -> bool {
    if !proposal
        .get("expected_state_revision")
        .and_then(Value::as_int)
        .is_some_and(|revision| revision >= 0)
    {
        return false;
    }
    let Some(action) = proposal.get("action") else {
        return false;
    };
    let Some(attrs) = action.get("attributes").and_then(Value::as_obj) else {
        return false;
    };
    let Some(workflow) = attrs
        .get("workflow_id")
        .and_then(Value::as_str)
        .filter(|w| is_name(w))
    else {
        return false;
    };
    let binding = &identity.binding;
    let target = format!(
        "workflow:{}/{}/{workflow}",
        binding.tenant_id, binding.project_id
    );
    action.get("kind").and_then(Value::as_str) == Some(RUNNER_EFFECT_KIND)
        && action
            .get("resource")
            .and_then(|v| v.get("canonical_resource_id"))
            .and_then(Value::as_str)
            == Some(&target)
        && action
            .get("requested_capabilities")
            .and_then(Value::as_arr)
            .is_some_and(<[Value]>::is_empty)
        && attrs.len() == 6
        && ["from_state", "to_state", "criterion_id", "evaluator_id"]
            .into_iter()
            .all(|key| attrs.get(key).and_then(Value::as_str).is_some_and(is_name))
        && attrs.get("from_state") != attrs.get("to_state")
        && attrs
            .get("acceptance_record_id")
            .and_then(Value::as_str)
            .is_some_and(is_id)
}

#[cfg(test)]
#[allow(clippy::expect_used)]
mod tests {
    use super::*;
    use crate::config::HostBinding;
    use writ_broker::keys::KeyId;

    fn identity() -> ConnectionIdentity {
        ConnectionIdentity {
            os_principal: "uid:1000".into(),
            session_id: "sess-test".into(),
            binding: HostBinding {
                uid: 1000,
                tenant_id: "tenant".into(),
                project_id: "project".into(),
                principal_id: "principal".into(),
                roles: vec![],
                adapter_id: "qualified-runner".into(),
                ingress_key_id: KeyId::parse("ingress/test").expect("test key id"),
            },
        }
    }

    #[test]
    fn runner_proposal_is_bound_to_the_connection_and_cannot_choose_an_adapter_or_program() {
        let proposal = r#"{"expected_state_revision":1,"action":{
            "kind":"runner.evaluate",
            "resource":{"canonical_resource_id":"workflow:tenant/project/workflow"},
            "attributes":{"workflow_id":"workflow","from_state":"draft","to_state":"done",
                "criterion_id":"test","evaluator_id":"canary","acceptance_record_id":"record"},
            "requested_capabilities":[]
        }}"#;
        let parse = |text: &str| json::parse(text.as_bytes()).expect("proposal JSON");
        let identity = identity();
        assert!(runner_proposal(&identity, &parse(proposal)));

        for (original, replacement) in [
            (r#""expected_state_revision":1,"#, ""),
            (
                r#""expected_state_revision":1"#,
                r#""expected_state_revision":-1"#,
            ),
            ("runner.evaluate", "fs.write"),
            (
                "workflow:tenant/project/workflow",
                "workflow:other/project/workflow",
            ),
            (r#""evaluator_id":"canary""#, r#""program":"exit 0""#),
            (
                r#""requested_capabilities":[]"#,
                r#""requested_capabilities":["network"]"#,
            ),
        ] {
            assert!(!runner_proposal(
                &identity,
                &parse(&proposal.replace(original, replacement))
            ));
        }
    }

    #[test]
    fn an_expired_rpc_keeps_the_runner_work_in_the_shutdown_drain() {
        let lifecycle = Arc::new(Lifecycle::default());
        let (send, queue) = mpsc::sync_channel(1);
        let dispatch = Dispatch(send, None);
        let response = dispatch.request(&lifecycle, &identity(), Value::Null, Duration::ZERO, None);
        assert_eq!(response, generic());
        assert_eq!(lifecycle.in_flight(), 1);

        lifecycle.stop();
        let response = dispatch.request(&lifecycle, &identity(), Value::Null, Duration::ZERO, None);
        assert_eq!(response, refused(SERVICE_STOPPING));
        let work = queue.try_recv().expect("original work still accounted for");
        assert!(Instant::now() >= work.deadline);
        drop(work);
        assert_eq!(lifecycle.in_flight(), 0);
    }
}
