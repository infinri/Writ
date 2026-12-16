#![forbid(clippy::disallowed_types)]

//! `writ-serviced` (M5a-04; J-1, J-2): the single-owner trusted service.
//!
//! Usage: `writ-serviced --config <path>` serves; `writ-serviced --init --config <path>`
//! creates the ledger and the snapshot store; `--init-runner <manifest>` provisions new
//! runner stores from protected local inputs; `writ-serviced --print-static-facts --config
//! <path>` prints the `writ-static-facts/1` object for the configured fact plan, observed as
//! this process (the operator runs it as the service user and records it in the readiness
//! report, J-9). The `--trial-readback` mode consumes one bounded JSON request from
//! standard input and reads a scoped record from the stopped ledger. No key is passed
//! on the command line.
//! The `--bootstrap-admin` mode runs one offline enrollment over private operator
//! standard input and output while the service ledger is stopped. The
//! `--bootstrap-status` mode reads the committed enrollment audit sequence.
//!
//! Order when serving, each step failing closed with a non-zero exit before the next:
//! 1. umask 0077 (J-2);
//! 2. configuration (`writ-service-config/1`; exit 2 when refused);
//! 3. the J-1 startup identity check: real and effective uid and gid equal the configured
//!    service ids, neither is 0, no supplementary group (exit 3);
//! 4. the rest is [`writ_service::daemon::run`]: inherited sockets (socket activation),
//!    open and own the ledger, stores and keys, the start-time sweep, serve and announce on
//!    standard output, then the J-8 graceful shutdown at the first `SIGTERM` or `SIGINT`
//!    (second signal: exit 4; hard deadline: exit 5).
//!
//! `SIGTERM` and `SIGINT` are registered (Tokio `signal`) right after the configuration is
//! loaded, before anything is opened; the socket-activation variables are read once, then.

use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::process::ExitCode;

use writ_hostsys::deployment::{observe, static_facts_value};
use writ_hostsys::sock::ListenEnv;
use writ_hostsys::sock::{check_service_identity, process_identity, restrict_umask};
use writ_service::config::ServiceConfig;
use writ_service::{
    bootstrap::{maintenance, BootstrapProfile},
    daemon, shutdown, trial_readback, Service,
};

const USAGE: &str = "usage: writ-serviced [--init [--governed-waivers] | --init-runner <manifest> | --print-static-facts | --trial-readback | --bootstrap-admin [--governed-waivers] | --bootstrap-status [--governed-waivers]] --config <path>";

enum Mode {
    Serve,
    Init,
    InitRunner(PathBuf),
    PrintFacts,
    TrialReadback,
    BootstrapAdmin,
    BootstrapStatus,
}

fn args() -> Option<(Mode, PathBuf, BootstrapProfile)> {
    let mut mode = Mode::Serve;
    let mut config = None;
    let mut it = std::env::args_os().skip(1);
    let mut mode_set = false;
    let mut governed_waivers = false;
    while let Some(a) = it.next() {
        match a.to_str()? {
            "--governed-waivers" if !governed_waivers => governed_waivers = true,
            "--config" if config.is_none() => config = Some(PathBuf::from(it.next()?)),
            "--init" if !mode_set => {
                mode = Mode::Init;
                mode_set = true;
            }
            "--init-runner" if !mode_set => {
                mode = Mode::InitRunner(PathBuf::from(it.next()?));
                mode_set = true;
            }
            "--trial-readback" if !mode_set => {
                mode = Mode::TrialReadback;
                mode_set = true;
            }
            "--bootstrap-admin" if !mode_set => {
                mode = Mode::BootstrapAdmin;
                mode_set = true;
            }
            "--bootstrap-status" if !mode_set => {
                mode = Mode::BootstrapStatus;
                mode_set = true;
            }
            "--print-static-facts" if !mode_set => {
                mode = Mode::PrintFacts;
                mode_set = true;
            }
            _ => return None,
        }
    }
    let profile = match (governed_waivers, &mode) {
        (false, _) => BootstrapProfile::Service,
        (true, Mode::Init | Mode::BootstrapAdmin | Mode::BootstrapStatus) => {
            BootstrapProfile::GovernedWaivers
        }
        _ => return None,
    };
    Some((mode, config?, profile))
}

fn main() -> ExitCode {
    restrict_umask();
    let Some((mode, path, profile)) = args() else {
        eprintln!("writ-serviced: {USAGE}");
        return ExitCode::from(2);
    };
    let config = match ServiceConfig::load(&path) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("writ-serviced: {e}");
            return ExitCode::from(2);
        }
    };
    let (signals, listen) = match mode {
        Mode::Serve => match shutdown::signals() {
            Ok(rx) => (Some(rx), ListenEnv::of_process()),
            Err(e) => {
                eprintln!("writ-serviced: signal handling unavailable: {:?}", e.kind());
                return ExitCode::from(1);
            }
        },
        _ => (None, ListenEnv::default()),
    };
    if let Mode::PrintFacts = mode {
        let Some(d) = &config.deployment else {
            eprintln!("writ-serviced: no deployment fact plan configured");
            return ExitCode::from(2);
        };
        let text =
            writ_broker::writ_kernel::json::canonical(&static_facts_value(&observe(&d.plan)));
        return match text {
            Ok(t) => {
                println!("{t}");
                ExitCode::SUCCESS
            }
            Err(_) => ExitCode::from(1),
        };
    }
    let identity = match process_identity() {
        Ok(i) => i,
        Err(e) => {
            eprintln!("writ-serviced: identity unavailable: {}", e.kind());
            return ExitCode::from(3);
        }
    };
    if let Err(why) = check_service_identity(&identity, config.service_uid, config.service_gid) {
        eprintln!("writ-serviced: refusing to run: startup identity check failed ({why:?})");
        return ExitCode::from(3);
    }
    if let Mode::TrialReadback = mode {
        return readback(&config);
    }
    if let Mode::BootstrapAdmin = mode {
        return bootstrap_admin(profile, &config);
    }
    if let Mode::BootstrapStatus = mode {
        return match maintenance::status_for_profile(
            profile,
            &config,
            io::stdin().lock(),
            io::stdout().lock(),
        ) {
            Ok(()) => ExitCode::SUCCESS,
            Err(maintenance::MaintenanceError::Input) => {
                eprintln!("writ-serviced: bootstrap status input refused");
                ExitCode::from(2)
            }
            Err(_) => {
                eprintln!("writ-serviced: bootstrap status unavailable");
                ExitCode::from(1)
            }
        };
    }
    let initialized = match mode {
        Mode::Init => Some(match profile {
            BootstrapProfile::Service => Service::initialize(&config),
            BootstrapProfile::GovernedWaivers => {
                writ_ledger_sqlite::SqliteLedger::create_governed_waivers(&config.ledger)
                    .map(drop)
                    .map_err(writ_service::StartError::Ledger)
            }
        }),
        Mode::InitRunner(path) => Some(Service::initialize_runner(config.clone(), &path)),
        _ => None,
    };
    if let Some(result) = initialized {
        return match result {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("writ-serviced: init refused: {e}");
                ExitCode::from(1)
            }
        };
    }
    match signals {
        Some(rx) => ExitCode::from(daemon::run(config, rx, &listen)),
        None => ExitCode::from(1),
    }
}

fn bootstrap_admin(profile: BootstrapProfile, config: &ServiceConfig) -> ExitCode {
    match maintenance::run_for_profile(profile, config, io::stdin().lock(), io::stdout().lock()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(maintenance::MaintenanceError::Input) => {
            eprintln!("writ-serviced: bootstrap input refused");
            ExitCode::from(2)
        }
        Err(maintenance::MaintenanceError::AcknowledgmentLost) => {
            eprintln!("writ-serviced: bootstrap committed, acknowledgment unavailable");
            ExitCode::from(1)
        }
        Err(maintenance::MaintenanceError::EnrollmentOutcomeUnknown) => {
            eprintln!("writ-serviced: bootstrap commit outcome unknown, reconcile the stopped ledger before retrying");
            ExitCode::from(1)
        }
        Err(_) => {
            eprintln!("writ-serviced: bootstrap did not complete, review stopped ledger state");
            ExitCode::from(1)
        }
    }
}

fn readback(config: &ServiceConfig) -> ExitCode {
    let mut request = Vec::new();
    let input = io::stdin()
        .lock()
        .take(trial_readback::MAX_REQUEST_BYTES as u64 + 1)
        .read_to_end(&mut request);
    if input.is_err() {
        eprintln!("writ-serviced: trial readback input unavailable");
        return ExitCode::from(2);
    }
    match trial_readback::inspect(&config.ledger, &request) {
        Ok(output) => {
            if write_readback(io::stdout().lock(), &output).is_err() {
                eprintln!("writ-serviced: trial readback result unavailable");
                return ExitCode::from(1);
            }
            ExitCode::SUCCESS
        }
        Err(trial_readback::InspectError::Request) => {
            eprintln!("writ-serviced: trial readback input refused");
            ExitCode::from(2)
        }
        Err(trial_readback::InspectError::Store(_)) => {
            eprintln!("writ-serviced: trial readback ledger unavailable");
            ExitCode::from(1)
        }
    }
}

fn write_readback(
    mut output: impl Write,
    result: &writ_broker::writ_kernel::json::Value,
) -> io::Result<()> {
    let text = writ_broker::writ_kernel::json::canonical(result)
        .map_err(|_| io::Error::other("cannot encode trial readback result"))?;
    writeln!(output, "{text}")?;
    output.flush()
}

#[cfg(test)]
mod tests {
    use super::*;
    use writ_broker::writ_kernel::json::Value;

    #[test]
    fn readback_result_requires_delivery() -> io::Result<()> {
        struct FailedFlush;

        impl Write for FailedFlush {
            fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
                Ok(bytes.len())
            }

            fn flush(&mut self) -> io::Result<()> {
                Err(io::ErrorKind::BrokenPipe.into())
            }
        }

        let mut bytes = Vec::new();
        write_readback(&mut bytes, &Value::Null)?;
        assert_eq!(bytes, b"null\n");
        assert!(matches!(
            write_readback(FailedFlush, &Value::Null),
            Err(error) if error.kind() == io::ErrorKind::BrokenPipe
        ));
        Ok(())
    }
}
