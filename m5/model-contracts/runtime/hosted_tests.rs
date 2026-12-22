use super::*;
use std::{
    fs,
    net::{Ipv4Addr, TcpListener},
    os::unix::fs::{DirBuilderExt, PermissionsExt},
    os::unix::net::UnixListener,
    path::PathBuf,
    process::ChildStdout,
    sync::atomic::AtomicUsize,
};

use writ_kernel::json::{Digest, Value};
use writ_model_contract::{Proposal, Request, Scope, Task};

use crate::stream::{ReservationJournal, Usage};

const CURL: &str = "/usr/bin/curl";
const SCOPED: Scope<'_> = Scope {
    tenant: "fixture",
    project: "provider",
};
const REQUEST: Request<'_> = Request {
    task: Task::Code,
    prompt: "quoted \"word\"\nbackslash \\ and snow ☃",
    capability: Capability::Text,
};
const LIMITS: Limits = Limits {
    bytes: 4096,
    events: 8,
    input_tokens: 8,
    output_tokens: 4,
};
const ATTEMPT: TransportAttempt<'_> = TransportAttempt {
    request_id: "req",
    provider_id: "test",
    sequence: 1,
};
const FIXTURE_USAGE: Usage = Usage {
    input_tokens: 3,
    output_tokens: 2,
};

struct FixtureDir(PathBuf);

impl FixtureDir {
    fn new() -> Self {
        static SEQUENCE: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "writ-tls-{}-{}",
            std::process::id(),
            SEQUENCE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
        Self(path)
    }

    fn cert(&self) -> PathBuf {
        self.0.join("cert.pem")
    }

    fn key(&self) -> PathBuf {
        self.0.join("key.pem")
    }

    fn issue_cert(&self, hostname: &str) {
        let status = Command::new("/usr/bin/openssl")
            .args(["req", "-x509", "-newkey", "rsa:2048", "-nodes"])
            .args(["-days", "1", "-subj", &format!("/CN={hostname}")])
            .args([
                "-addext",
                &format!("subjectAltName=DNS:{hostname}"),
                "-keyout",
            ])
            .arg(self.key())
            .arg("-out")
            .arg(self.cert())
            .stderr(Stdio::null())
            .status()
            .unwrap();
        assert!(status.success());
    }

    fn provider(&self, mode: &str) -> (u16, Transfer, BufReader<ChildStdout>) {
        let mut child = Transfer(
            Command::new("/usr/bin/python3")
                .arg("-B")
                .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("hosted_fixture.py"))
                .arg(self.cert())
                .arg(self.key())
                .arg(mode)
                .stdout(Stdio::piped())
                .spawn()
                .unwrap(),
        );
        let mut stdout = BufReader::new(child.0.stdout.take().unwrap());
        let mut port = String::new();
        stdout.read_line(&mut port).unwrap();
        (port.trim().parse().unwrap(), child, stdout)
    }
}

impl Drop for FixtureDir {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

struct Count(u64);

impl InputCounter for Count {
    fn count(&self, model: &str, body: &str) -> Result<u64, Failure> {
        assert_eq!(model, "fixture");
        let document = writ_kernel::json::parse(body.as_bytes()).unwrap();
        let messages = document.get("messages").unwrap().as_arr().unwrap();
        assert_eq!(
            messages[0].get("content").unwrap().as_str(),
            Some(REQUEST.prompt)
        );
        Ok(self.0)
    }
}

#[test]
fn counting_review_vectors_use_the_selected_model_and_actual_message_and_tool_body() {
    struct ShapeCounter;
    impl InputCounter for ShapeCounter {
        fn count(&self, model: &str, body: &str) -> Result<u64, Failure> {
            if model != "fixture" {
                return Err(Failure::Correlation);
            }
            let body = writ_kernel::json::parse(body.as_bytes()).unwrap();
            assert_eq!(body.get("model").unwrap().as_str(), Some(model));
            assert_eq!(body.get("max_completion_tokens").unwrap().as_int(), Some(4));
            let messages = body.get("messages").unwrap().as_arr().unwrap();
            assert_eq!(messages.len(), 1);
            assert_eq!(messages[0].get("role").unwrap().as_str(), Some("user"));
            assert_eq!(
                messages[0].get("content").unwrap().as_str(),
                Some(REQUEST.prompt)
            );
            Ok(match body.get("tools") {
                Some(tools) => {
                    assert_eq!(tools.as_arr().unwrap().len(), 3);
                    assert_eq!(body.get("tool_choice").unwrap().as_str(), Some("required"));
                    11
                }
                None => 3,
            })
        }
    }
    let mut cases = [
        CountingCase {
            request: REQUEST,
            output_limit: 4,
            expected_input_tokens: 3,
        },
        CountingCase {
            request: Request {
                capability: Capability::StructuredTools,
                ..REQUEST
            },
            output_limit: 4,
            expected_input_tokens: 11,
        },
    ];
    assert_eq!(
        validate_input_counts("fixture", &ShapeCounter, &cases),
        Ok(())
    );
    let binding = Provider {
        capabilities: &[Capability::Text, Capability::StructuredTools],
        input_counter: &ShapeCounter,
        ..provider(443, Path::new("/opt/writ/ca.pem"), &Count(0), "fixture")
    };
    assert_eq!(binding.validate_input_references(&cases), Ok(()));
    assert_eq!(
        binding.validate_input_references(&cases[..1]),
        Err(CountingError::MissingCapability(
            Capability::StructuredTools
        )),
    );
    assert_eq!(
        validate_input_counts("different-model", &ShapeCounter, &cases),
        Err(CountingError::Counter {
            case: 0,
            error: Failure::Correlation
        }),
    );
    cases[1].expected_input_tokens = 10;
    assert_eq!(
        binding.validate_input_references(&cases),
        Err(CountingError::Mismatch {
            case: 1,
            expected: 10,
            actual: 11
        }),
    );
    cases[1].expected_input_tokens = u64::MAX;
    assert_eq!(
        binding.validate_input_references(&cases),
        Err(CountingError::InvalidReference { case: 1 }),
    );
}

fn input_reference(expected: u64, capability: Capability) -> String {
    let request = Request {
        capability,
        ..REQUEST
    };
    let body = chat_completions_body("fixture", &request, LIMITS.output_tokens).unwrap();
    let digest = Digest::of_bytes(body.as_bytes());
    let capability = match capability {
        Capability::Text => "text",
        Capability::StructuredTools => "structured_tools",
    };
    let prompt = Value::Str(request.prompt.into()).to_json_text();
    format!(
        r#"{{"capability":"{capability}","prompt":{prompt},"output_limit":4,
            "expected_input_tokens":{expected},"body_sha256":"{}"}}"#,
        digest.hex(),
    )
}

#[test]
fn reference_admission_refuses_encoder_drift_counter_mismatch_and_missing_coverage() {
    let text = input_reference(3, Capability::Text);
    let tools = input_reference(3, Capability::StructuredTools);
    let settings = |capabilities: &str, references: &str| {
        format!(
            r#"{{"version":3,"curl":"/opt/writ/curl","providers":[{{
            "id":"one","model":"fixture","capabilities":[{capabilities}],
            "residency":"hosted_eu","hostname":"model.example","address":"127.0.0.1:443",
            "ca_bundle":"/opt/writ/ca.pem","ca_directory":"/opt/writ/empty-ca-directory",
            "input_references":[{references}]
            }}]}}"#,
        )
    };
    let text_only = r#""text""#;
    let both = r#""text","structured_tools""#;
    let bind = |settings: &str, counter: &dyn InputCounter| {
        Installation::load(settings.as_bytes())?
            .bind(|_, _| {
                Some(ProviderBindings {
                    bearer: "dummy-fixture",
                    input_counter: counter,
                })
            })
            .map(|providers| providers.len())
    };
    assert_eq!(
        bind(&settings(both, &format!("{text},{tools}")), &Count(3)),
        Ok(1)
    );
    for invalid in [
        settings(text_only, ""),
        settings(both, &text),
        settings(text_only, &format!("{text},{text}")),
        settings(text_only, &format!("{text},{tools}")),
        settings(
            text_only,
            &text.replace(r#""output_limit":4"#, r#""output_limit":5"#),
        ),
        settings(text_only, &text).replace(r#""model":"fixture""#, r#""model":"fixture-rev2""#),
    ] {
        assert_eq!(
            bind(&invalid, &Count(3)),
            Err(crate::ConfigError::InputReferences)
        );
    }
    assert_eq!(
        bind(&settings(text_only, &text), &Count(4)),
        Err(crate::ConfigError::InputReferences)
    );
}

#[derive(Default)]
struct Journal {
    reserved: Vec<(u64, Usage)>,
    measured: Vec<(u64, Usage)>,
    refuse: bool,
    namespace: Option<&'static str>,
}

impl ReservationJournal for Journal {
    fn meter_namespace(&self) -> Option<&str> {
        self.namespace
    }

    fn reserve(&mut self, attempt: TransportAttempt<'_>, limit: Usage) -> io::Result<()> {
        if self.refuse {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        self.reserved.push((attempt.sequence, limit));
        Ok(())
    }

    fn record_final(&mut self, attempt: TransportAttempt<'_>, measured: Usage) -> io::Result<()> {
        self.measured.push((attempt.sequence, measured));
        Ok(())
    }
}

fn provider<'a>(port: u16, ca_bundle: &'a Path, counter: &'a Count, id: &'a str) -> Provider<'a> {
    Provider {
        id,
        model: "fixture",
        capabilities: &[Capability::Text],
        residency: Residency::HostedEu,
        endpoint: Endpoint {
            hostname: "model.example",
            address: (Ipv4Addr::LOCALHOST, port).into(),
            ca_bundle: Some(ca_bundle),
            ca_directory: None,
        },
        bearer: "dummy-fixture",
        input_counter: counter,
    }
}

fn hosted<'a>(providers: &'a [Provider<'a>], policies: &'a [RoutingPolicy<'a>]) -> Hosted<'a> {
    Hosted {
        providers,
        policies,
        curl: Path::new(CURL),
    }
}

fn approved<'a>(providers: &'a [&'a str], endpoints: &'a [&'a str]) -> [RoutingPolicy<'a>; 1] {
    [RoutingPolicy {
        scope: SCOPED,
        allowed_providers: providers,
        allowed_residencies: &[Residency::HostedEu],
        approved_endpoints: endpoints,
    }]
}

fn input() -> ManagedRequest<'static> {
    ManagedRequest {
        scope: SCOPED,
        request: REQUEST,
        limits: LIMITS,
    }
}

fn meter(meter_path: &Path) -> Config {
    Config::load(
        format!(
            r#"{{"version":1,"providers":[],"policies":[],"meter":{{"socket":"{}","peer_uid":{}}}}}"#,
            meter_path.display(),
            rustix::process::geteuid().as_raw(),
        )
        .as_bytes(),
    )
    .unwrap()
}

fn bound_meter(meter_path: &Path) -> Config {
    Config::load(
        format!(
            r#"{{"version":2,"providers":[],"policies":[],"meter":{{
                "socket":"{}","peer_uid":{},"namespace":"fixture-ledger"}}}}"#,
            meter_path.display(),
            rustix::process::geteuid().as_raw(),
        )
        .as_bytes(),
    )
    .unwrap()
}

fn meter_reply(listener: &UnixListener, sequence: u64, id: &str, usage: Option<Usage>) {
    use writ_kernel::json::{self, Value};

    let (mut peer, _) = listener.accept().unwrap();
    let mut request = Vec::new();
    peer.read_to_end(&mut request).unwrap();
    let attempt = TransportAttempt {
        request_id: "req",
        provider_id: id,
        sequence,
    };
    let mut expected = crate::meter::lookup_message(attempt).unwrap();
    assert_eq!(json::parse(&request), Ok(Value::Obj(expected.clone())));
    if let Some(usage) = usage {
        expected.insert(
            "input_tokens".into(),
            Value::Int(usage.input_tokens.try_into().unwrap()),
        );
        expected.insert(
            "output_tokens".into(),
            Value::Int(usage.output_tokens.try_into().unwrap()),
        );
        peer.write_all(Value::Obj(expected).to_json_text().as_bytes())
            .unwrap();
    }
}

fn control(cancelled: &AtomicBool, timeout: Duration) -> Control<'_> {
    Control {
        deadline: Instant::now() + timeout,
        cancellation: cancelled,
        expired: Cell::new(false),
    }
}

fn exchange(provider: &Provider<'_>, control: &Control<'_>) -> Result<Vec<u8>, Failure> {
    exchange_with_curl(Path::new(CURL), provider, control)
}

fn exchange_with_curl(
    curl: &Path,
    provider: &Provider<'_>,
    control: &Control<'_>,
) -> Result<Vec<u8>, Failure> {
    Hosted {
        curl,
        ..hosted(&[], &[])
    }
    .exchange(
        provider,
        &provider.url().unwrap(),
        control,
        ATTEMPT,
        Capability::Text,
        LIMITS,
        &chat_completions_body("fixture", &REQUEST, LIMITS.output_tokens).unwrap(),
    )
}

#[test]
fn tls_outage_falls_back_and_requires_the_independent_attempt_charge() {
    let dir = FixtureDir::new();
    let expensive = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    expensive.set_nonblocking(true).unwrap();
    dir.issue_cert("model.example");
    let ca_bundle = dir.cert();
    let count = Count(3);
    let bundle = dir.0.join("reviewed-curl");
    let digest = |file: &Path| {
        let hash = Command::new("/usr/bin/sha256sum")
            .arg(file)
            .output()
            .unwrap();
        assert!(hash.status.success());
        let hash = std::str::from_utf8(&hash.stdout).unwrap();
        hash.split_ascii_whitespace().next().unwrap().to_owned()
    };
    let curl_digest = digest(Path::new(CURL));
    let ca_digest = digest(&ca_bundle);
    let packager = Path::new(env!("CARGO_MANIFEST_DIR")).join("../package-curl.sh");
    let package = |curl_digest: &str, ca_digest: &str| {
        Command::new(&packager)
            .args([CURL, curl_digest])
            .arg(&bundle)
            .arg(&ca_bundle)
            .arg(ca_digest)
            .output()
            .unwrap()
            .status
    };
    assert!(!package(&"0".repeat(64), &ca_digest).success());
    assert!(!bundle.exists());
    assert!(!package(&curl_digest, &"0".repeat(64)).success());
    assert!(!bundle.exists());
    assert!(package(&curl_digest, &ca_digest).success());
    assert!(!package(&curl_digest, &ca_digest).success());
    // The glibc amd64 package can use its reviewed interpreter in production.
    // Other supported builds retain the platform curl entry point.
    #[cfg(all(target_arch = "x86_64", target_env = "gnu"))]
    let installed = {
        let observed = Command::new("/usr/bin/python3")
            .arg("-B")
            .arg(packager.with_file_name("curl-runtime.py"))
            .arg("--bundle")
            .arg(&bundle)
            .args([
                "observe",
                "--curl-sha256",
                &curl_digest,
                "--ca-sha256",
                &ca_digest,
            ])
            .output()
            .unwrap();
        assert!(
            observed.status.success(),
            "{}",
            String::from_utf8_lossy(&observed.stderr)
        );
        let profile = dir.0.join("runtime-profile.json");
        fs::write(&profile, observed.stdout).unwrap();
        let verified = dir.0.join("profiled-curl");
        let staged = Command::new(&packager)
            .arg("--runtime-profile")
            .arg(&profile)
            .args([digest(&profile).as_str(), CURL, &curl_digest])
            .arg(&verified)
            .arg(&ca_bundle)
            .arg(&ca_digest)
            .output()
            .unwrap();
        assert!(
            staged.status.success(),
            "{}",
            String::from_utf8_lossy(&staged.stderr)
        );
        (verified.clone(), verified.join("curl-verified"))
    };
    #[cfg(not(all(target_arch = "x86_64", target_env = "gnu")))]
    let installed = (bundle.clone(), bundle.join("curl"));
    // Exercise the installed launcher with the hosted runtime's clean
    // environment before starting the one-shot TLS peers.
    let installed_version = Command::new(&installed.1)
        .env_clear()
        .args(["--disable", "--version"])
        .output()
        .unwrap();
    assert!(
        installed_version.status.success(),
        "installed curl startup failed: {}",
        String::from_utf8_lossy(&installed_version.stderr)
    );
    let (outage_port, mut outage, _) = dir.provider("unavailable");
    let (healthy_port, mut healthy, _) = dir.provider("healthy");
    let expensive_port = expensive.local_addr().unwrap().port();
    let reference = input_reference(3, Capability::Text);
    let expensive_reference = input_reference(8, Capability::Text);
    let settings = format!(
        r#"{{"version":3,"curl":"{curl}","providers":[
          {{"id":"expensive","model":"fixture","capabilities":["text"],"residency":"hosted_eu",
            "hostname":"model.example","address":"127.0.0.1:{expensive_port}","ca_bundle":"{ca}","ca_directory":"{capath}",
            "input_references":[{expensive_reference}]}},
          {{"id":"outage","model":"fixture","capabilities":["text"],"residency":"hosted_eu",
            "hostname":"model.example","address":"127.0.0.1:{outage_port}","ca_bundle":"{ca}","ca_directory":"{capath}",
            "input_references":[{reference}]}},
          {{"id":"healthy","model":"fixture","capabilities":["text"],"residency":"hosted_eu",
            "hostname":"model.example","address":"127.0.0.1:{healthy_port}","ca_bundle":"{ca}","ca_directory":"{capath}",
            "input_references":[{reference}]}}]}}"#,
        curl = installed.1.display(),
        ca = installed.0.join("ca.pem").display(),
        capath = installed.0.join("empty-ca-directory").display(),
    );
    let installation = Installation::load(settings.as_bytes()).unwrap();
    assert_eq!(
        installation.bind(|_, _| None).err(),
        Some(crate::ConfigError::UnknownProvider),
    );
    let providers = installation
        .bind(|id, model| {
            assert_eq!(model, "fixture");
            Some(ProviderBindings {
                bearer: "dummy-fixture",
                input_counter: if id == "expensive" { &Count(8) } else { &count },
            })
        })
        .unwrap();
    let endpoints: Vec<_> = providers
        .iter()
        .map(|provider| provider.url().unwrap())
        .collect();
    let endpoints: Vec<_> = endpoints.iter().map(String::as_str).collect();
    let policies = approved(&["expensive", "outage", "healthy"], &endpoints);
    let path = dir.0.join("meter.sock");
    let meter_config = bound_meter(&path);
    let listener = UnixListener::bind(path).unwrap();
    let observations = thread::spawn(move || {
        let uid = rustix::process::geteuid().as_raw();
        for (sequence, id, usage) in [(1, "outage", None), (2, "healthy", Some(FIXTURE_USAGE))] {
            crate::meter::serve_bound_meter_lookup(
                listener.accept().unwrap().0,
                uid,
                Duration::from_secs(1),
                "fixture-ledger",
                |lookup| {
                    let attempt = lookup.attempt();
                    assert_eq!((attempt.sequence, attempt.provider_id), (sequence, id));
                    Ok(usage.map(|usage| crate::meter::final_charge(attempt, usage).unwrap()))
                },
            )
            .unwrap();
        }
    });

    let runtime = Hosted {
        providers: &providers,
        policies: &policies,
        curl: installation.curl(),
    };
    let mut journal = Journal {
        namespace: Some("fixture-ledger"),
        ..Journal::default()
    };
    let mut budget = TokenBudget::with_journal(
        "req",
        Usage {
            input_tokens: 7,
            output_tokens: 8,
        },
        &mut journal,
    );
    let mut charges = Vec::new();
    let result = runtime
        .run(
            &meter_config,
            input(),
            &mut budget,
            Duration::from_secs(4),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |observation| {
                charges.push((observation.attempt.sequence, observation.measured));
            },
        )
        .unwrap();
    assert_eq!(result.proposals, vec![Proposal::Text("answer".into())]);
    assert_eq!(result.usage, FIXTURE_USAGE);
    assert_eq!(charges, vec![(1, None), (2, Some(FIXTURE_USAGE))]);
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 1,
            output_tokens: 2,
        }
    );
    let reserved = Usage {
        input_tokens: 3,
        output_tokens: LIMITS.output_tokens,
    };
    drop(budget);
    assert_eq!(journal.reserved, vec![(1, reserved), (2, reserved)]);
    assert_eq!(journal.measured, vec![(2, FIXTURE_USAGE)]);
    assert_eq!(
        expensive.accept().unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    observations.join().unwrap();
    assert!(outage.0.wait().unwrap().success());
    assert!(healthy.0.wait().unwrap().success());
}

#[test]
fn no_connection_or_reservation_for_unapproved_or_over_budget_input() {
    let dir = FixtureDir::new();
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    listener.set_nonblocking(true).unwrap();
    let ca_bundle = dir.cert();
    let providers = [provider(
        listener.local_addr().unwrap().port(),
        &ca_bundle,
        &Count(9),
        "test",
    )];
    let meter = meter(&dir.0.join("unused.sock"));
    let url = providers[0].url().unwrap();
    let allowed = &[url.as_str()];
    let policy = approved(&["test"], allowed);
    let runtime = hosted(&providers, &policy);
    let mut volatile = TokenBudget::new("req", FIXTURE_USAGE);
    assert_eq!(
        runtime.run(
            &meter,
            input(),
            &mut volatile,
            Duration::from_secs(1),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |_| panic!("attempted charge"),
        ),
        Err(RunError::InvalidRequest),
    );
    let wrong_meter = bound_meter(&dir.0.join("unused.sock"));
    let mut unbound = Journal::default();
    let mut budget = TokenBudget::with_journal("req", FIXTURE_USAGE, &mut unbound);
    assert_eq!(
        runtime.run(
            &wrong_meter,
            input(),
            &mut budget,
            Duration::from_secs(1),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |_| panic!("attempted charge"),
        ),
        Err(RunError::InvalidRequest),
    );
    drop(budget);
    assert!(unbound.reserved.is_empty());
    for endpoints in [&[][..], &[url.as_str()][..]] {
        let policy = approved(&["test"], endpoints);
        let runtime = hosted(&providers, &policy);
        let allowance = Usage {
            input_tokens: LIMITS.input_tokens,
            output_tokens: LIMITS.output_tokens,
        };
        let mut journal = Journal::default();
        let mut budget = TokenBudget::with_journal("req", allowance, &mut journal);
        let outcome = runtime.run(
            &meter,
            input(),
            &mut budget,
            Duration::from_secs(1),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |_| panic!("attempted charge"),
        );
        assert_eq!(
            outcome,
            if endpoints.is_empty() {
                Err(RunError::Managed(ManagedFailure::NoEligibleProvider))
            } else {
                Err(RunError::InvalidRequest)
            }
        );
        assert_eq!(budget.remaining(), allowance);
        drop(budget);
        assert!(journal.reserved.is_empty());
        assert!(journal.measured.is_empty());
        assert_eq!(
            listener.accept().unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
    }
}

#[test]
fn journal_failure_prevents_any_provider_or_meter_connection() {
    let dir = FixtureDir::new();
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let meter_listener = UnixListener::bind(dir.0.join("meter.sock")).unwrap();
    listener.set_nonblocking(true).unwrap();
    meter_listener.set_nonblocking(true).unwrap();
    let ca = dir.cert();
    let providers = [provider(
        listener.local_addr().unwrap().port(),
        &ca,
        &Count(3),
        "test",
    )];
    let url = providers[0].url().unwrap();
    let urls = [url.as_str()];
    let policies = approved(&["test"], &urls);
    let runtime = hosted(&providers, &policies);
    let meter = meter(&dir.0.join("meter.sock"));
    let mut journal = Journal {
        refuse: true,
        ..Journal::default()
    };
    let allowance = Usage {
        input_tokens: 8,
        output_tokens: 4,
    };
    let mut budget = TokenBudget::with_journal("req", allowance, &mut journal);
    assert_eq!(
        runtime.run(
            &meter,
            input(),
            &mut budget,
            Duration::from_secs(1),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |_| panic!("attempted charge"),
        ),
        Err(RunError::Managed(ManagedFailure::Attempts(
            MeteredFailure::AccountingUnavailable
        )))
    );
    assert_eq!(budget.remaining(), Usage::default());
    assert_eq!(
        listener.accept().unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    assert_eq!(
        meter_listener.accept().unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
}

#[test]
fn provider_report_above_preflight_bound_is_withheld_and_still_charged() {
    let dir = FixtureDir::new();
    dir.issue_cert("model.example");
    let (port, mut child, _) = dir.provider("healthy");
    let ca = dir.cert();
    let fallback = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    fallback.set_nonblocking(true).unwrap();
    let providers = [
        provider(port, &ca, &Count(2), "test"),
        provider(
            fallback.local_addr().unwrap().port(),
            &ca,
            &Count(3),
            "fallback",
        ),
    ];
    let endpoints = providers.each_ref().map(|provider| provider.url().unwrap());
    let endpoints = endpoints.each_ref().map(String::as_str);
    let policies = approved(&["test", "fallback"], &endpoints);
    let runtime = hosted(&providers, &policies);
    let path = dir.0.join("meter.sock");
    let meter = meter(&path);
    let listener = UnixListener::bind(path).unwrap();
    let meter_worker =
        thread::spawn(move || meter_reply(&listener, 1, "test", Some(FIXTURE_USAGE)));
    let mut journal = Journal::default();
    let mut budget = TokenBudget::with_journal(
        "req",
        Usage {
            input_tokens: 8,
            output_tokens: 8,
        },
        &mut journal,
    );
    assert!(matches!(
        runtime.run(
            &meter,
            input(),
            &mut budget,
            Duration::from_secs(4),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |_| {},
        ),
        Err(RunError::Managed(ManagedFailure::Attempts(
            MeteredFailure::MeasurementExceedsReservation
        )))
    ));
    drop(budget);
    assert_eq!(journal.measured, vec![(1, FIXTURE_USAGE)]);
    assert_eq!(
        fallback.accept().unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    meter_worker.join().unwrap();
    assert!(child.0.wait().unwrap().success());
}

#[test]
fn provider_rejection_is_reported_after_persisting_the_exact_charge() {
    let dir = FixtureDir::new();
    dir.issue_cert("model.example");
    let (port, mut child, _) = dir.provider("unavailable");
    let ca = dir.cert();
    let providers = [provider(port, &ca, &Count(3), "test")];
    let url = providers[0].url().unwrap();
    let endpoints = [url.as_str()];
    let policies = approved(&["test"], &endpoints);
    let runtime = hosted(&providers, &policies);
    let path = dir.0.join("meter.sock");
    let meter = meter(&path);
    let listener = UnixListener::bind(path).unwrap();
    let meter_worker =
        thread::spawn(move || meter_reply(&listener, 1, "test", Some(FIXTURE_USAGE)));
    let mut journal = Journal::default();
    let mut budget = TokenBudget::with_journal(
        "req",
        Usage {
            input_tokens: FIXTURE_USAGE.input_tokens,
            output_tokens: LIMITS.output_tokens,
        },
        &mut journal,
    );
    assert_eq!(
        runtime.run(
            &meter,
            input(),
            &mut budget,
            Duration::from_secs(4),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |_| {},
        ),
        Err(RunError::Managed(ManagedFailure::Attempts(
            MeteredFailure::Stream(Failure::ProviderError)
        )))
    );
    drop(budget);
    assert_eq!(journal.measured, vec![(1, FIXTURE_USAGE)]);
    meter_worker.join().unwrap();
    assert!(child.0.wait().unwrap().success());
}

#[test]
fn generation_deadline_expires_during_accounting_and_precludes_fallback() {
    let dir = FixtureDir::new();
    dir.issue_cert("model.example");
    let (port, mut outage, _) = dir.provider("unavailable");
    let fallback = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    fallback.set_nonblocking(true).unwrap();
    let ca = dir.cert();
    let providers = [
        provider(port, &ca, &Count(3), "outage"),
        provider(
            fallback.local_addr().unwrap().port(),
            &ca,
            &Count(3),
            "fallback",
        ),
    ];
    let first_url = providers[0].url().unwrap();
    let second_url = providers[1].url().unwrap();
    let urls = [first_url.as_str(), second_url.as_str()];
    let policies = approved(&["outage", "fallback"], &urls);
    let runtime = hosted(&providers, &policies);
    let path = dir.0.join("meter.sock");
    let meter = meter(&path);
    let listener = UnixListener::bind(path).unwrap();
    let generation_timeout = Duration::from_secs(2);
    let meter_worker = thread::spawn(move || {
        let (peer, _) = listener.accept().unwrap();
        thread::sleep(generation_timeout);
        drop(peer);
    });

    let mut journal = Journal::default();
    let mut budget = TokenBudget::with_journal(
        "req",
        Usage {
            input_tokens: 16,
            output_tokens: 8,
        },
        &mut journal,
    );
    let mut attempts = Vec::new();
    assert_eq!(
        runtime.run(
            &meter,
            input(),
            &mut budget,
            generation_timeout,
            Duration::from_secs(4),
            &AtomicBool::new(false),
            |observation| attempts.push(observation),
        ),
        Err(RunError::DeadlineExceeded(ManagedFailure::Attempts(
            MeteredFailure::MeasurementUnavailable
        )))
    );
    assert_eq!(attempts.len(), 1);
    assert_eq!(attempts[0].attempt.provider_id, "outage");
    assert_eq!(attempts[0].measured, None);
    drop(budget);
    assert_eq!(journal.reserved.len(), 1);
    assert_eq!(
        fallback.accept().unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    meter_worker.join().unwrap();
    assert!(outage.0.wait().unwrap().success());
}

#[test]
fn rejects_redirect_and_incomplete_http_even_with_valid_sse() {
    let dir = FixtureDir::new();
    dir.issue_cert("model.example");
    let redirect = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    redirect.set_nonblocking(true).unwrap();
    let ca_bundle = dir.cert();
    let cancelled = AtomicBool::new(false);
    for (mode, failure) in [
        (
            format!("redirect:{}", redirect.local_addr().unwrap().port()),
            Failure::ProviderError,
        ),
        ("truncated".into(), Failure::Transport),
    ] {
        let (port, mut child, _) = dir.provider(&mode);
        let provider = provider(port, &ca_bundle, &Count(3), "test");
        assert_eq!(
            exchange(&provider, &control(&cancelled, Duration::from_secs(4))),
            Err(failure)
        );
        assert!(child.0.wait().unwrap().success());
    }
    assert_eq!(
        redirect.accept().unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
}

#[test]
fn observes_cancellation_during_tls_handshake_and_blocked_response_body() {
    let dir = FixtureDir::new();
    dir.issue_cert("model.example");
    let ca_bundle = dir.cert();
    for mode in ["handshake", "body"] {
        let (port, mut child, mut stdout) = dir.provider(mode);
        let provider = provider(port, &ca_bundle, &Count(3), "test");
        let cancelled = AtomicBool::new(false);
        thread::scope(|scope| {
            let cancel = scope.spawn(|| {
                let mut signal = String::new();
                stdout.read_line(&mut signal).unwrap();
                assert_eq!(signal, "blocked\n");
                cancelled.store(true, Ordering::Release);
            });
            let control = control(&cancelled, Duration::from_secs(4));
            assert_eq!(exchange(&provider, &control), Err(Failure::Cancelled));
            assert!(!control.expired.get());
            cancel.join().unwrap();
        });
        assert!(child.0.wait().unwrap().success());
    }
}

#[test]
fn isolated_trust_overrides_an_additional_trusted_ca_directory() {
    let server = FixtureDir::new();
    let unrelated = FixtureDir::new();
    server.issue_cert("model.example");
    unrelated.issue_cert("unused.example");
    let platform = server.0.join("platform-ca");
    fs::create_dir(&platform).unwrap();
    fs::copy(server.cert(), platform.join("trusted.pem")).unwrap();
    assert!(Command::new("/usr/bin/openssl")
        .arg("rehash")
        .arg(&platform)
        .status()
        .unwrap()
        .success());
    let empty = unrelated.0.join("empty");
    fs::create_dir(&empty).unwrap();
    let wrapper = unrelated.0.join("fixture-curl");
    fs::write(
        &wrapper,
        b"#!/bin/sh\nexec /usr/bin/curl --disable --capath \"$(/usr/bin/readlink -- \"$0.ca-directory\")\" \"$@\"\n",
    )
    .unwrap();
    std::os::unix::fs::symlink(&platform, unrelated.0.join("fixture-curl.ca-directory")).unwrap();
    fs::set_permissions(&wrapper, fs::Permissions::from_mode(0o700)).unwrap();

    let bundle = unrelated.cert();
    let cancelled = AtomicBool::new(false);
    let (legacy_port, mut legacy, _) = server.provider("healthy");
    let mut binding = provider(legacy_port, &bundle, &Count(3), "test");
    assert!(exchange_with_curl(
        &wrapper,
        &binding,
        &control(&cancelled, Duration::from_secs(4))
    )
    .is_ok());
    assert!(legacy.0.wait().unwrap().success());

    let (isolated_port, mut isolated, _) = server.provider("rejected-certificate");
    binding.endpoint.address.set_port(isolated_port);
    binding.endpoint.ca_directory = Some(&empty);
    assert_eq!(
        exchange_with_curl(
            &wrapper,
            &binding,
            &control(&cancelled, Duration::from_secs(4))
        ),
        Err(Failure::Transport)
    );
    assert!(isolated.0.wait().unwrap().success());
}

#[test]
fn isolated_trust_refuses_a_missing_or_populated_directory_before_connecting() {
    let dir = FixtureDir::new();
    let ca_directory = dir.0.join("empty-ca-directory");
    let ca_bundle = dir.cert();
    let peer = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    peer.set_nonblocking(true).unwrap();
    let mut binding = provider(
        peer.local_addr().unwrap().port(),
        &ca_bundle,
        &Count(3),
        "test",
    );
    binding.endpoint.ca_directory = Some(&ca_directory);
    let cancelled = AtomicBool::new(false);
    let control = control(&cancelled, Duration::from_secs(4));
    assert_eq!(exchange(&binding, &control), Err(Failure::Transport));
    fs::create_dir(&ca_directory).unwrap();
    fs::write(ca_directory.join("unreviewed.pem"), "").unwrap();
    assert_eq!(exchange(&binding, &control), Err(Failure::Transport));
    let url = binding.url().unwrap();
    let endpoints = [url.as_str()];
    let policies = approved(&["test"], &endpoints);
    let providers = [binding];
    let runtime = hosted(&providers, &policies);
    let mut journal = Journal::default();
    let mut budget = TokenBudget::with_journal(
        "req",
        Usage {
            input_tokens: LIMITS.input_tokens,
            output_tokens: LIMITS.output_tokens,
        },
        &mut journal,
    );
    assert!(matches!(
        runtime.run(
            &meter(&dir.0.join("unused-meter.sock")),
            input(),
            &mut budget,
            Duration::from_secs(4),
            Duration::from_secs(1),
            &cancelled,
            |_| unreachable!("an unopened attempt cannot have a charge observation"),
        ),
        Err(RunError::InvalidRequest)
    ));
    drop(budget);
    assert!(journal.reserved.is_empty());
    assert_eq!(peer.accept().unwrap_err().kind(), io::ErrorKind::WouldBlock);
}

#[test]
fn authenticates_the_bound_hostname_and_expires_while_blocked() {
    let dir = FixtureDir::new();
    dir.issue_cert("other.example");
    let ca_bundle = dir.cert();
    let (port, mut wrong_host, _) = dir.provider("rejected-certificate");
    let (blocked_port, mut blocked, _signals) = dir.provider("handshake");
    let cancelled = AtomicBool::new(false);
    let binding = provider(port, &ca_bundle, &Count(3), "test");
    assert_eq!(
        exchange(&binding, &control(&cancelled, Duration::from_secs(4))),
        Err(Failure::Transport)
    );
    assert!(wrong_host.0.wait().unwrap().success());

    let binding = provider(blocked_port, &ca_bundle, &Count(3), "test");
    let control = control(&cancelled, Duration::from_secs(1));
    assert_eq!(exchange(&binding, &control), Err(Failure::Transport));
    assert!(control.expired.get());
    assert!(blocked.0.wait().unwrap().success());
}

#[test]
fn requires_the_exact_http_status_before_consuming_provider_events() {
    let headers = "Content-Type: text/event-stream\r\n\r\n";
    for status in ["2000 OK", "200OK", "1000 Continue"] {
        let input = format!("HTTP/1.1 {status}\r\n{headers}");
        assert_eq!(
            read_response_headers(&mut input.as_bytes()),
            Err(Failure::Malformed)
        );
    }
    let input =
        format!("HTTP/1.1 103 Early Hints\r\n\r\nHTTP/1.1 200\r\n{headers}data: [DONE]\r\n\r\n");
    let mut remaining = input.as_bytes();
    read_response_headers(&mut remaining).unwrap();
    assert_eq!(remaining, b"data: [DONE]\r\n\r\n");
}
