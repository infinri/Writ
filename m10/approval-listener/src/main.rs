//! Loopback WebAuthn listener over the scoped PostgreSQL M4 authority.
mod backend;
#[allow(
    dead_code,
    reason = "the shared signal module also defines the configurable drain maximum"
)]
#[path = "../../../approval-server/src/shutdown.rs"]
mod shutdown;

use postgres::Config;
use std::io::{IsTerminal, Read};
use std::process::ExitCode;
use std::sync::atomic::AtomicBool;
use std::sync::mpsc::RecvTimeoutError;
use std::sync::Arc;
use std::time::{Duration, Instant};
use writ_approval::listener::{ApprovalListener, Limits, ListenerConfig, RP_ID};
use writ_approval::verifier::PasskeyVerifier;
use writ_broker::clock::{Boottime, HostClock, SystemWall};
use writ_broker::human::ApprovalChannel;
use writ_broker::writ_kernel::json::{self, Value};
use writ_ledger_postgres::{MigrationBinding, PostgresLedger};

// Keep the final database handle on the main thread through HTTP runtime
// shutdown. postgres::Client also shuts down its private runtime on drop.
struct Bound {
    listener: ApprovalListener,
    _authority: Arc<backend::Page<HostClock>>,
}

fn bind(profile: &[u8]) -> Result<Bound, &'static str> {
    let doc = json::parse(profile).map_err(|_| "invalid profile")?;
    let fields = doc.as_obj().ok_or("invalid profile")?;
    let text = |key: &str| {
        fields
            .get(key)
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty() && !s.contains('\0'))
            .ok_or("invalid field")
    };
    let port = |key: &str| {
        fields
            .get(key)
            .and_then(Value::as_int)
            .and_then(|i| u16::try_from(i).ok())
            .filter(|v| *v > 0)
            .ok_or("invalid port")
    };
    let identity = |key: &str| {
        text(key).and_then(|s| {
            if s.len() <= 128
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b".:_-".contains(&b))
            {
                Ok(s)
            } else {
                Err("invalid identity")
            }
        })
    };
    if fields.len() != 15 || text("contract")? != "writ-postgres-approval-channel/1" {
        return Err("invalid profile");
    }
    let listener_port = port("listener_port")?;
    let issuer = identity("subject_issuer")?;
    let verifier = Arc::new(
        PasskeyVerifier::new(RP_ID, &format!("http://localhost:{listener_port}"))
            .map_err(|_| "invalid verifier")?,
    );
    let channel = ApprovalChannel::new(verifier.clone(), verifier, identity("channel")?)
        .ok_or("invalid channel")?;
    let binding = MigrationBinding::new(
        text("tenant")?.into(),
        text("project")?.into(),
        text("source")?.into(),
        text("stage")?.into(),
    )
    .map_err(|_| "invalid migration binding")?;
    let epoch = fields
        .get("epoch")
        .and_then(Value::as_int)
        .and_then(|i| u64::try_from(i).ok())
        .ok_or("invalid epoch")?;
    let mut config = Config::new();
    config
        .host(text("database_host")?)
        .port(port("database_port")?)
        .dbname(text("database")?)
        .user(text("login")?)
        .password(text("password")?);
    let mut ledger =
        PostgresLedger::connect_tls(&config, text("ca_pem")?.as_bytes(), binding, epoch)
            .map_err(|_| "ledger unavailable")?;
    let clock =
        HostClock::start(SystemWall, Boottime, &mut ledger).map_err(|_| "clock unavailable")?;
    if clock.is_blocked() {
        return Err("startup rollback");
    }
    let authority = ledger.with_m4_channel(channel, clock);
    authority
        .m4_credential_id_lengths()
        .map_err(|_| "M4 channel unavailable")?;
    let backend = Arc::new(backend::Page(authority));
    let listener = ApprovalListener::bind(
        ListenerConfig {
            port: listener_port,
            subject_issuer: issuer.to_owned(),
            limits: Limits::default(),
        },
        backend.clone(),
    )
    .map_err(|_| "listener unavailable")?;
    Ok(Bound {
        listener,
        _authority: backend,
    })
}

fn run() -> Result<(), &'static str> {
    if std::env::args_os().count() != 1 || std::io::stdin().is_terminal() {
        return Err("private profile required on standard input");
    }
    let signals = shutdown::signals().map_err(|_| "signal handler unavailable")?;
    let mut profile = Vec::new();
    std::io::stdin()
        .lock()
        .take(65537)
        .read_to_end(&mut profile)
        .map_err(|_| "profile unavailable")?;
    if profile.len() > 65536 {
        return Err("oversized profile");
    }
    let Bound {
        listener,
        _authority,
    } = bind(&profile)?;
    drop(profile);
    let control = listener.control();
    eprintln!(
        "PostgreSQL approval listener ready at {}",
        listener.origin()
    );
    let server = std::thread::spawn(move || listener.serve(Arc::new(AtomicBool::new(false))));
    loop {
        match signals.recv_timeout(Duration::from_millis(100)) {
            Ok(_) => break,
            Err(RecvTimeoutError::Timeout) if !server.is_finished() => {}
            Err(_) => return Err("listener stopped"),
        }
    }
    control.stop_accepting_work();
    let drain = shutdown::DEFAULT_DRAIN;
    shutdown::arm(signals, drain).map_err(|_| "shutdown watchdog unavailable")?;
    control.wait_idle(Instant::now() + drain);
    control.exit();
    server
        .join()
        .map_err(|_| "listener interrupted")?
        .map_err(|_| "listener failed")
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(reason) => {
            eprintln!("PostgreSQL approval listener: {reason}");
            ExitCode::FAILURE
        }
    }
}
