//! One-shot CLI entry point for a reviewed J-2 installation binding.

#![forbid(unsafe_code)]

mod command;

use std::ffi::OsString;
use std::io::{self, Write};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::process::ExitCode;
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use command::{HostCommand, Outcome};
use writ_kernel::json;

const CONNECT_TIMEOUT: Duration = Duration::from_secs(2);
const EXCHANGE_TIMEOUT: Duration = Duration::from_secs(10);

fn main() -> ExitCode {
    let Some((socket, command)) = installation_binding() else {
        eprintln!("writ-host: reviewed installation binding unavailable");
        return ExitCode::FAILURE;
    };
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    let args: Vec<_> = args.iter().map(OsString::as_os_str).collect();
    let outcome = command.run(&args, || connect(socket));

    let delivered = json::canonical(&outcome.report()).is_ok_and(|line| {
        let mut stdout = io::stdout().lock();
        writeln!(stdout, "{line}")
            .and_then(|()| stdout.flush())
            .is_ok()
    });
    if delivered {
        return ExitCode::from(outcome.exit_code());
    }
    if matches!(outcome, Outcome::Receipt { .. } | Outcome::Uncertain { .. }) {
        eprintln!("writ-host: result unavailable, read back the original idempotency key");
        return ExitCode::from(3);
    }
    eprintln!("writ-host: result unavailable");
    ExitCode::FAILURE
}

fn installation_binding() -> Option<(&'static Path, HostCommand)> {
    let socket = Path::new(option_env!("WRIT_HOST_SOCKET")?);
    if !socket.is_absolute() {
        return None;
    }
    let uid = option_env!("WRIT_HOST_SERVICE_UID")?.parse::<u32>().ok()?;
    let command = HostCommand::new(uid, EXCHANGE_TIMEOUT)?;
    Some((socket, command))
}

fn connect(socket: &'static Path) -> io::Result<UnixStream> {
    let (sender, receiver) = mpsc::channel();
    // A local Unix connect can block on a full backlog. The one-shot process
    // exits after the deadline even if this connector is still blocked. It
    // performs no exchange and never sends bytes on its own.
    thread::Builder::new().spawn(move || {
        let _ = sender.send(UnixStream::connect(socket));
    })?;
    receiver
        .recv_timeout(CONNECT_TIMEOUT)
        .map_err(|error| match error {
            mpsc::RecvTimeoutError::Timeout => io::ErrorKind::TimedOut,
            mpsc::RecvTimeoutError::Disconnected => io::ErrorKind::BrokenPipe,
        })?
}
