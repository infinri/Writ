//! Optional HTTPS transport for installation-approved OpenAI Chat Completions routes.

use std::{
    cell::Cell,
    io::{self, BufRead, BufReader, Cursor, Read, Write},
    net::{IpAddr, SocketAddr},
    os::fd::AsFd,
    path::Path,
    process::{Child, Command, Stdio},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

use rustix::{
    event::{poll, PollFd, PollFlags, Timespec},
    fs::{fcntl_getfl, fcntl_setfl, OFlags},
    io::Errno,
};
use writ_agent_runner_stub::{eligible_routes, Route};
use writ_model_contract::{Capability, Egress, Residency, RoutingPolicy};

use crate::{
    openai::{chat_completions_body, normalize_chat_completions},
    stream::{
        consume_eligible_ndjson, Completed, Failure, Limits, ManagedFailure, ManagedRequest,
        MeterReading, MeteredFailure, TokenBudget, TransportAttempt,
    },
    ChargeObservation, Config, RunError,
};

mod counting;
mod installation;

pub use counting::{validate_input_counts, CountingCase, CountingError};
pub use installation::{Installation, ProviderBindings};

const POLL_INTERVAL: Duration = Duration::from_millis(25);
const MAX_HEADER_BYTES: u64 = 16 * 1024;

// Values here come from the installation, never the model request.
pub struct Endpoint<'a> {
    pub hostname: &'a str,
    pub address: SocketAddr,
    pub ca_bundle: Option<&'a Path>,
    /// Explicit empty certificate directory for bundle-only installations.
    pub ca_directory: Option<&'a Path>,
}

impl Endpoint<'_> {
    fn trust_directory_empty(&self) -> bool {
        self.ca_directory.is_none_or(|directory| {
            std::fs::read_dir(directory).is_ok_and(|mut entries| entries.next().is_none())
        })
    }
}

pub struct Provider<'a> {
    pub id: &'a str,
    pub model: &'a str,
    pub capabilities: &'a [Capability],
    pub residency: Residency,
    pub endpoint: Endpoint<'a>,
    pub bearer: &'a str,
    pub input_counter: &'a dyn InputCounter,
}

/// Local, bounded preflight against the selected model and exact serialized
/// request, including message framing and tool schemas. The implementation
/// must supply a provider-unit upper bound covering the full request.
pub trait InputCounter {
    fn count(&self, model: &str, body: &str) -> Result<u64, Failure>;
}

pub struct Hosted<'a> {
    pub providers: &'a [Provider<'a>],
    pub policies: &'a [RoutingPolicy<'a>],
    /// Absolute path to the installation-owned curl executable.
    pub curl: &'a Path,
}

impl Hosted<'_> {
    /// Apply the installation's scoped egress policy and execute eligible
    /// attempts against one durably journaled request budget and a separate
    /// authenticated meter.
    #[allow(clippy::too_many_arguments)]
    pub fn run<'a>(
        &'a self,
        meter: &Config,
        input: ManagedRequest<'_>,
        budget: &mut TokenBudget<'a>,
        generation_timeout: Duration,
        meter_timeout: Duration,
        cancellation: &AtomicBool,
        mut observe_charge: impl FnMut(ChargeObservation<'a>),
    ) -> Result<Completed, RunError> {
        let url = self
            .providers
            .iter()
            .map(Provider::url)
            .collect::<Option<Vec<_>>>()
            .ok_or(RunError::InvalidRequest)?;
        if !self.curl.is_absolute()
            || !budget.has_reservation_journal()
            || budget.meter_namespace() != meter.meter_namespace()
            || !crate::meter::valid_request_id(budget.request_id())
            || !valid_timeout(generation_timeout)
            || !valid_timeout(meter_timeout)
        {
            return Err(RunError::InvalidRequest);
        }
        let candidates: Vec<_> = self.providers.iter().zip(&url).collect();
        let eligible = eligible_routes(
            self.policies,
            &candidates,
            input.scope,
            input.request.capability,
            |(provider, url)| Route {
                id: provider.id,
                residency: provider.residency,
                egress: Egress::Endpoint(url),
                capabilities: provider.capabilities,
            },
        )
        .map_err(|error| RunError::Managed(ManagedFailure::Routing(error)))?;
        let control = Control {
            deadline: Instant::now() + generation_timeout,
            cancellation,
            expired: Cell::new(false),
        };
        let limits = input.limits;
        let request = input.request;
        let preflight_refused = Cell::new(false);
        let result = consume_eligible_ndjson(
            eligible
                .take_while(|_| control.check().is_ok() || control.cancelled())
                .filter_map(|(provider, url)| {
                    if control.cancelled() {
                        // Let the common stream path report cancellation without
                        // preparing a body or reserving an attempt.
                        return Some((provider.id, (*provider, *url, String::new()), limits));
                    }
                    if !provider.endpoint.trust_directory_empty() {
                        preflight_refused.set(true);
                        return None;
                    }
                    let body =
                        chat_completions_body(provider.model, &request, limits.output_tokens)
                            .and_then(|body| {
                                let count = provider.input_counter.count(provider.model, &body)?;
                                if count == 0 || count > limits.input_tokens {
                                    return Err(Failure::Budget);
                                }
                                Ok((body, count))
                            });
                    if control.cancelled() {
                        return Some((provider.id, (*provider, *url, String::new()), limits));
                    }
                    if control.check().is_err() {
                        return None;
                    }
                    match body {
                        Ok((body, count)) => Some((
                            provider.id,
                            (*provider, *url, body),
                            Limits {
                                input_tokens: count,
                                ..limits
                            },
                        )),
                        Err(_) => {
                            preflight_refused.set(true);
                            None
                        }
                    }
                }),
            request,
            budget,
            |attempt, (provider, url, body), limit, request| {
                self.exchange(
                    provider,
                    url,
                    &control,
                    attempt,
                    request.capability,
                    Limits {
                        input_tokens: limit.input_tokens,
                        ..limits
                    },
                    &body,
                )
                .map(Cursor::new)
            },
            || control.cancelled(),
            |attempt| {
                let measured = meter.reconcile_charge(attempt, meter_timeout).ok();
                observe_charge(ChargeObservation { attempt, measured });
                measured.map(|usage| MeterReading { attempt, usage })
            },
        );
        match result {
            Err(failure @ ManagedFailure::Attempts(MeteredFailure::Stream(Failure::Cancelled))) => {
                Err(RunError::Managed(failure))
            }
            Err(failure) if control.expired.get() => Err(RunError::DeadlineExceeded(failure)),
            Err(ManagedFailure::NoEligibleProvider) if preflight_refused.get() => {
                Err(RunError::InvalidRequest)
            }
            outcome => outcome.map_err(RunError::Managed),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn exchange(
        &self,
        provider: &Provider<'_>,
        url: &str,
        control: &Control<'_>,
        attempt: TransportAttempt<'_>,
        capability: Capability,
        limits: Limits,
        body: &str,
    ) -> Result<Vec<u8>, Failure> {
        control.check().map_err(|_| control.failure())?;
        let endpoint = &provider.endpoint;
        let address = match endpoint.address.ip() {
            IpAddr::V4(ip) => ip.to_string(),
            IpAddr::V6(ip) => format!("[{ip}]"),
        };
        let resolve = format!(
            "{}:{}:{address}",
            endpoint.hostname,
            endpoint.address.port()
        );
        let mut command = Command::new(self.curl);
        command
            .env_clear()
            .arg("--disable")
            .args([
                "--silent",
                "--globoff",
                "--proto",
                "=https",
                "--proxy",
                "",
                "--max-redirs",
                "0",
                "--tlsv1.2",
                "--http1.1",
                "--no-buffer",
                "--dump-header",
                "-",
                "--resolve",
                &resolve,
                "--url",
                url,
                "--config",
                "-",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        if let Some(bundle) = endpoint.ca_bundle {
            command.arg("--cacert").arg(bundle);
        }
        if let Some(directory) = endpoint.ca_directory {
            // OpenSSL-backed curl otherwise retains its compiled-in CApath
            // even when an explicit CAfile is passed.
            if !endpoint.trust_directory_empty() {
                return Err(Failure::Transport);
            }
            command.arg("--capath").arg(directory);
        }
        let mut child = Transfer(command.spawn().map_err(|_| Failure::Transport)?);
        let mut stdin = Pipe::new(child.0.stdin.take().ok_or(Failure::Transport)?, control)
            .map_err(|_| Failure::Transport)?;
        stdin
            .write_all(transfer_input(provider.bearer, body).as_bytes())
            .map_err(|_| control.failure())?;
        drop(stdin);
        let stdout = Pipe::new(child.0.stdout.take().ok_or(Failure::Transport)?, control)
            .map_err(|_| Failure::Transport)?;
        let mut response = BufReader::new(stdout);
        if let Err(error) = read_response_headers(&mut response) {
            return Err(match error {
                Failure::Transport => control.failure(),
                Failure::Incomplete => {
                    child.finish(control)?;
                    error
                }
                _ => error,
            });
        }
        let result = normalize_chat_completions(
            &mut response,
            attempt,
            provider.model,
            capability,
            limits,
            || control.cancelled(),
        )?;
        child.finish(control)?;
        Ok(result)
    }
}

impl Provider<'_> {
    fn url(&self) -> Option<String> {
        let hostname = self.endpoint.hostname;
        let port = self.endpoint.address.port();
        if !crate::config::valid_identifier(self.id)
            || !crate::config::valid_identifier(self.model)
            || !valid_hostname(hostname)
            || !valid_address(self.endpoint.address)
            || self
                .endpoint
                .ca_bundle
                .is_some_and(|path| !path.is_absolute())
            || self.endpoint.ca_directory.is_some_and(|path| {
                self.endpoint.ca_bundle.is_none()
                    || !path.is_absolute()
                    || path.as_os_str().as_encoded_bytes().contains(&b':')
            })
            || !(1..=4096).contains(&self.bearer.len())
            || !self
                .bearer
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b"-._~+/=".contains(&byte))
        {
            return None;
        }
        let authority = if port == 443 {
            hostname.to_owned()
        } else {
            format!("{hostname}:{port}")
        };
        Some(format!("https://{authority}/v1/chat/completions"))
    }
}

fn valid_address(address: SocketAddr) -> bool {
    address.port() != 0 && !matches!(address, SocketAddr::V6(address) if address.scope_id() != 0)
}

fn valid_hostname(hostname: &str) -> bool {
    hostname.len() <= 253
        && hostname.contains('.')
        && hostname
            .as_bytes()
            .last()
            .is_some_and(u8::is_ascii_lowercase)
        && hostname.split('.').all(|label| {
            (1..=63).contains(&label.len())
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label
                    .bytes()
                    .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
        })
}

fn valid_timeout(timeout: Duration) -> bool {
    !timeout.is_zero() && timeout <= Duration::from_secs(300)
}

fn transfer_input(bearer: &str, body: &str) -> String {
    let escaped = body.replace('\\', "\\\\").replace('"', "\\\"");
    format!(
        "header = \"Authorization: Bearer {bearer}\"\n\
         header = \"Content-Type: application/json\"\n\
         header = \"Accept: text/event-stream\"\n\
         data-binary = \"{escaped}\"\n"
    )
}

fn read_response_headers(response: &mut impl BufRead) -> Result<(), Failure> {
    let mut headers = response.take(MAX_HEADER_BYTES);
    let mut line = Vec::new();
    loop {
        read_header(&mut headers, &mut line)?;
        let status = line
            .strip_prefix(b"HTTP/1.1 ")
            .or_else(|| line.strip_prefix(b"HTTP/1.0 "))
            .and_then(|status| status.split_at_checked(3))
            .filter(|(_, reason)| reason.is_empty() || reason.starts_with(b" "))
            .map(|(code, _)| code)
            .filter(|status| status.iter().all(u8::is_ascii_digit))
            .ok_or(Failure::Malformed)?;
        let informational = status[0] == b'1' && status != b"101";
        if !informational && status != b"200" {
            return Err(Failure::ProviderError);
        }
        let mut content_type = None;
        loop {
            read_header(&mut headers, &mut line)?;
            if line.is_empty() {
                break;
            }
            let separator = line
                .iter()
                .position(|byte| *byte == b':')
                .ok_or(Failure::Malformed)?;
            let (name, value) = line.split_at(separator);
            let value = &value[1..];
            if name.eq_ignore_ascii_case(b"content-type") {
                let value = value.split(|byte| *byte == b';').next().unwrap_or_default();
                if content_type
                    .replace(
                        value
                            .trim_ascii()
                            .eq_ignore_ascii_case(b"text/event-stream"),
                    )
                    .is_some()
                {
                    return Err(Failure::Malformed);
                }
            }
        }
        if !informational {
            return if content_type == Some(true) {
                Ok(())
            } else {
                Err(Failure::Malformed)
            };
        }
    }
}

fn read_header(headers: &mut io::Take<impl BufRead>, line: &mut Vec<u8>) -> Result<(), Failure> {
    line.clear();
    headers
        .read_until(b'\n', line)
        .map_err(|_| Failure::Transport)?;
    if headers.limit() == 0 {
        return Err(Failure::Budget);
    }
    if !line.ends_with(b"\r\n") {
        return Err(Failure::Incomplete);
    }
    line.truncate(line.len() - 2);
    Ok(())
}

struct Control<'a> {
    deadline: Instant,
    cancellation: &'a AtomicBool,
    expired: Cell<bool>,
}

impl Control<'_> {
    fn cancelled(&self) -> bool {
        self.cancellation.load(Ordering::Acquire)
    }

    fn failure(&self) -> Failure {
        if self.cancelled() {
            Failure::Cancelled
        } else {
            Failure::Transport
        }
    }

    fn check(&self) -> io::Result<Duration> {
        if self.cancelled() {
            return Err(io::ErrorKind::ConnectionAborted.into());
        }
        let remaining = self.deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            self.expired.set(true);
            return Err(io::ErrorKind::TimedOut.into());
        }
        Ok(remaining.min(POLL_INTERVAL))
    }
}

struct Pipe<'a, T> {
    fd: T,
    control: &'a Control<'a>,
}

impl<'a, T: AsFd> Pipe<'a, T> {
    fn new(fd: T, control: &'a Control<'a>) -> io::Result<Self> {
        fcntl_setfl(&fd, fcntl_getfl(&fd)? | OFlags::NONBLOCK)?;
        Ok(Self { fd, control })
    }

    fn wait(&self, interests: PollFlags) -> io::Result<()> {
        let mut fds = [PollFd::new(&self.fd, interests)];
        loop {
            let remaining = self.control.check()?;
            let timeout = Timespec {
                tv_sec: 0,
                tv_nsec: remaining.subsec_nanos().into(),
            };
            match poll(&mut fds, Some(&timeout)) {
                Ok(0) | Err(Errno::INTR) => {}
                Ok(_) => return Ok(()),
                Err(error) => return Err(error.into()),
            }
        }
    }
}

impl<T: AsFd + Read> Read for Pipe<'_, T> {
    fn read(&mut self, output: &mut [u8]) -> io::Result<usize> {
        loop {
            self.control.check()?;
            match self.fd.read(output) {
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    self.wait(PollFlags::IN)?
                }
                result => return result,
            }
        }
    }
}

impl<T: AsFd + Write> Write for Pipe<'_, T> {
    fn write(&mut self, input: &[u8]) -> io::Result<usize> {
        loop {
            self.control.check()?;
            match self.fd.write(input) {
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    self.wait(PollFlags::OUT)?
                }
                result => return result,
            }
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        self.fd.flush()
    }
}

struct Transfer(Child);

impl Transfer {
    fn finish(&mut self, control: &Control<'_>) -> Result<(), Failure> {
        loop {
            let remaining = control.check().map_err(|_| control.failure())?;
            match self.0.try_wait().map_err(|_| Failure::Transport)? {
                Some(status) if status.success() => return Ok(()),
                Some(status) => {
                    // Keep production failures independent of curl versions. The
                    // loopback fixture can identify a failed staged executable
                    // by its numeric exit status without logging its request.
                    #[cfg(test)]
                    eprintln!("hosted fixture transfer exit code: {:?}", status.code());
                    let _ = status;
                    return Err(Failure::Transport);
                }
                None => thread::sleep(remaining),
            }
        }
    }
}

impl Drop for Transfer {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[cfg(test)]
#[path = "hosted_tests.rs"]
mod tests;
