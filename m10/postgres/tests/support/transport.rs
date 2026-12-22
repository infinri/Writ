//! Connection loss injection against named sessions of the disposable cluster.
use std::{io, process::Command};

pub(super) fn terminate(name: &str, expected: usize) -> io::Result<()> {
    let mut command = Command::new("psql");
    if let Some(socket) = std::env::var_os("WRIT_M10_TEST_OWNER_SOCKET") {
        command.env("PGHOST", socket).env(
            "PGPORT",
            std::env::var_os("WRIT_M10_TEST_PORT")
                .ok_or_else(|| io::Error::other("missing fixture port"))?,
        );
    }
    // Names are fixture constants. Restrict input before quoting in SQL.
    if !name.starts_with("writ-disposable-")
        || !name.bytes().all(|b| b == b'-' || b.is_ascii_lowercase())
    {
        return Err(io::Error::other("invalid fixture application name"));
    }
    let sql = format!("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE application_name='{name}' AND usename IN ('fixture_worker','fixture_observer')");
    let output = command
        .args([
            "-U",
            "fixture_owner",
            "-d",
            "postgres",
            "-XAtw",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            &sql,
        ])
        .output()?;
    if !output.status.success() || output.stdout != b"t\n".repeat(expected) {
        return Err(io::Error::other(
            "failed to terminate the expected fixture sessions",
        ));
    }
    Ok(())
}
