//! Linux transport for an installation-provisioned local model peer and meter.

use std::{
    cell::Cell,
    io::{self, BufReader, Read, Write},
    net::Shutdown,
    os::unix::net::UnixStream,
    sync::atomic::{AtomicBool, Ordering},
    time::{Duration, Instant},
};

use rustix::{
    event::{poll, PollFd, PollFlags, Timespec},
    io::Errno,
    net::{
        connect, socket_with,
        sockopt::{socket_error, socket_peercred},
        AddressFamily, SocketAddrUnix, SocketFlags, SocketType,
    },
};
#[cfg(test)]
use writ_kernel::json;
use writ_kernel::json::{Map, Value};
use writ_model_contract::{Capability, Request, Scope, Task};

use crate::{
    config::{Config, LocalPeer, LocalProvider},
    meter::{self, lookup_message, valid_request_id, MAX_METER_BYTES},
    stream::{
        consume_eligible_ndjson, Completed, Failure, ManagedFailure, ManagedRequest, MeterReading,
        MeteredFailure, TokenBudget, TransportAttempt, Usage,
    },
};

const IO_POLL_INTERVAL: Duration = Duration::from_millis(25);
const MAX_PROMPT_BYTES: usize = 64 * 1024;

#[derive(Debug, PartialEq, Eq)]
pub enum RunError {
    InvalidRequest,
    DeadlineExceeded(ManagedFailure),
    Managed(ManagedFailure),
}

/// Accounting disposition for an attempted model exchange.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ChargeObservation<'a> {
    pub attempt: TransportAttempt<'a>,
    /// Absent when the exact charge could not be established.
    pub measured: Option<Usage>,
}

impl Config {
    /// Read the independent meter's final usage for a previously recorded attempt.
    /// The trusted caller supplies the original identity and retains its reservation
    /// on any error. Reconciliation never opens a provider connection or changes a
    /// live request budget. Use the installation configuration for the same meter
    /// namespace, including when a previously used provider has since been removed.
    pub fn reconcile_charge(
        &self,
        attempt: TransportAttempt<'_>,
        timeout: Duration,
    ) -> io::Result<Usage> {
        self.lookup_final_charge(attempt, timeout)?
            .ok_or_else(|| io::ErrorKind::InvalidData.into())
    }

    /// Read a final charge without opening a provider connection. A peer
    /// that closes without sending a reading yields `None`; this does not
    /// prove that an attempt was uncharged.
    pub fn lookup_final_charge(
        &self,
        attempt: TransportAttempt<'_>,
        timeout: Duration,
    ) -> io::Result<Option<Usage>> {
        lookup_charge(&self.meter, timeout, attempt, self.meter_namespace())
    }

    /// Run one scoped request through eligible local peers in configured order.
    /// The generation deadline is shared by all attempts; each attempted
    /// generation receives a separate bounded meter lookup, even after cancellation.
    /// Create a fresh budget with a request ID unique in the installation's
    /// meter namespace, including across process restarts. Retrying an uncertain
    /// charge uses its recorded identity rather than reissuing generation.
    /// Expiration retains the last metering or stream outcome. The observer
    /// receives each attempted charge before fallback or result delivery,
    /// allowing the caller to retain uncertain attempt identities.
    pub fn run<'a>(
        &'a self,
        input: ManagedRequest<'_>,
        budget: &mut TokenBudget<'a>,
        generation_timeout: Duration,
        meter_timeout: Duration,
        cancellation: &AtomicBool,
        mut observe_charge: impl FnMut(ChargeObservation<'a>),
    ) -> Result<Completed, RunError> {
        let generation_deadline = deadline(generation_timeout)?;
        deadline(meter_timeout)?;
        if input.request.prompt.len() > MAX_PROMPT_BYTES
            || !valid_request_id(budget.request_id())
            || budget.meter_namespace() != self.meter_namespace()
            || integer(input.limits.input_tokens).is_err()
            || integer(input.limits.output_tokens).is_err()
        {
            return Err(RunError::InvalidRequest);
        }

        let eligible = self
            .eligible(input.scope, input.request.capability)
            .map_err(|error| RunError::Managed(ManagedFailure::Routing(error)))?;
        let timed_out = Cell::new(false);
        let control = Control {
            deadline: generation_deadline,
            cancellation: Some(cancellation),
            timed_out: Some(&timed_out),
        };
        let scope = input.scope;
        let result = consume_eligible_ndjson(
            eligible
                .into_iter()
                .take_while(|_| {
                    if !cancellation.load(Ordering::Acquire)
                        && Instant::now() >= generation_deadline
                    {
                        timed_out.set(true);
                    }
                    !timed_out.get()
                })
                .map(|provider| (provider.id(), provider, input.limits)),
            input.request,
            budget,
            |attempt, provider, limit, request| {
                open_provider(provider, control, scope, attempt, limit, request)
                    .map_err(|_| Failure::Transport)
            },
            || cancellation.load(Ordering::Acquire),
            |attempt| {
                let reading = self.reconcile_charge(attempt, meter_timeout).ok();
                observe_charge(ChargeObservation {
                    attempt,
                    measured: reading,
                });
                reading.map(|usage| MeterReading { attempt, usage })
            },
        );
        match result {
            Err(failure @ ManagedFailure::Attempts(MeteredFailure::Stream(Failure::Cancelled))) => {
                Err(RunError::Managed(failure))
            }
            Err(failure) if timed_out.get() => Err(RunError::DeadlineExceeded(failure)),
            outcome => outcome.map_err(RunError::Managed),
        }
    }
}

fn deadline(timeout: Duration) -> Result<Instant, RunError> {
    if timeout.is_zero() || timeout > Duration::from_secs(300) {
        return Err(RunError::InvalidRequest);
    }
    Instant::now()
        .checked_add(timeout)
        .ok_or(RunError::InvalidRequest)
}

fn open_provider<'a>(
    provider: &LocalProvider,
    control: Control<'a>,
    scope: Scope<'_>,
    attempt: TransportAttempt<'_>,
    limit: Usage,
    request: &Request<'_>,
) -> io::Result<BufReader<Connection<'a>>> {
    let mut message = lookup_message(attempt).map_err(|_| io::ErrorKind::InvalidInput)?;
    message.extend([
        ("tenant".into(), Value::Str(scope.tenant.into())),
        ("project".into(), Value::Str(scope.project.into())),
        ("model".into(), Value::Str(provider.model().into())),
        (
            "task".into(),
            Value::Str(
                match request.task {
                    Task::Code => "code",
                    Task::Research => "research",
                    Task::Review => "review",
                }
                .into(),
            ),
        ),
        (
            "capability".into(),
            Value::Str(
                match request.capability {
                    Capability::Text => "text",
                    Capability::StructuredTools => "structured_tools",
                }
                .into(),
            ),
        ),
        ("prompt".into(), Value::Str(request.prompt.into())),
        ("max_input_tokens".into(), integer(limit.input_tokens)?),
        ("max_output_tokens".into(), integer(limit.output_tokens)?),
    ]);
    exchange(&provider.peer, control, message).map(BufReader::new)
}

fn lookup_charge(
    meter: &LocalPeer,
    timeout: Duration,
    attempt: TransportAttempt<'_>,
    namespace: Option<&str>,
) -> io::Result<Option<Usage>> {
    let message =
        meter::lookup_message_for(attempt, namespace).map_err(|_| io::ErrorKind::InvalidInput)?;
    let control = Control {
        deadline: deadline(timeout).map_err(|_| io::ErrorKind::InvalidInput)?,
        cancellation: None,
        timed_out: None,
    };
    // The meter lookup uses only attempt identity, never the prompt or the
    // provider-reported counts.
    let mut response = Vec::new();
    exchange(meter, control, message)?
        .take((MAX_METER_BYTES + 1) as u64)
        .read_to_end(&mut response)?;
    if let Some(namespace) = namespace {
        return meter::read_bound_charge(&response, attempt, namespace)
            .map_err(|_| io::ErrorKind::InvalidData.into());
    }
    if response.is_empty() {
        return Ok(None);
    }
    meter::read_charge(&response, attempt)
        .map(Some)
        .map_err(|_| io::ErrorKind::InvalidData.into())
}

/// Serve one read-only exact-attempt lookup on an accepted installation
/// meter socket. Only the configured client UID can query the final ledger.
pub fn serve_meter_lookup(
    stream: UnixStream,
    client_uid: u32,
    timeout: Duration,
    reply: impl FnOnce(&meter::Lookup) -> io::Result<Option<String>>,
) -> io::Result<()> {
    serve_lookup(stream, client_uid, timeout, None, reply)
}

/// Serve a lookup for the independently configured durable meter namespace.
/// The namespace match precedes all reads. Even a missing charge is bound to
/// the server namespace and exact attempt.
pub fn serve_bound_meter_lookup(
    stream: UnixStream,
    client_uid: u32,
    timeout: Duration,
    namespace: &str,
    reply: impl FnOnce(&meter::Lookup) -> io::Result<Option<String>>,
) -> io::Result<()> {
    serve_lookup(stream, client_uid, timeout, Some(namespace), reply)
}

fn serve_lookup(
    stream: UnixStream,
    client_uid: u32,
    timeout: Duration,
    namespace: Option<&str>,
    reply: impl FnOnce(&meter::Lookup) -> io::Result<Option<String>>,
) -> io::Result<()> {
    let mut connection = authenticated_meter_connection(stream, client_uid, timeout)?;
    let request = read_meter_frame(&mut connection)?;
    let lookup =
        meter::Lookup::decode_bound(&request, namespace).map_err(|_| io::ErrorKind::InvalidData)?;
    let response = reply(&lookup)?;
    let usage = response
        .as_ref()
        .map(|response| meter::read_charge(response.as_bytes(), lookup.attempt()))
        .transpose()
        .map_err(|_| io::ErrorKind::InvalidData)?;
    if let Some(namespace) = namespace {
        let bound = meter::bound_charge(lookup.attempt(), namespace, usage)
            .map_err(|_| io::ErrorKind::InvalidData)?;
        connection.write_all(bound.as_bytes())?;
    } else if let Some(response) = response {
        connection.write_all(response.as_bytes())?;
    }
    Ok(())
}

/// Serve one final-charge submission from the provisioned independent
/// producer. The caller must use a separate producer-only ingress socket.
/// Acknowledgment follows a successful durable commit or exact retry.
pub fn serve_meter_ingest(
    stream: UnixStream,
    producer_uid: u32,
    timeout: Duration,
    persist: impl FnOnce(&meter::FinalCharge) -> io::Result<()>,
) -> io::Result<()> {
    serve_ingest(stream, producer_uid, timeout, None, persist)
}

/// Accept a producer charge for this exact durable meter ledger.
pub fn serve_bound_meter_ingest(
    stream: UnixStream,
    producer_uid: u32,
    timeout: Duration,
    namespace: &str,
    persist: impl FnOnce(&meter::FinalCharge) -> io::Result<()>,
) -> io::Result<()> {
    serve_ingest(stream, producer_uid, timeout, Some(namespace), persist)
}

fn serve_ingest(
    stream: UnixStream,
    producer_uid: u32,
    timeout: Duration,
    namespace: Option<&str>,
    persist: impl FnOnce(&meter::FinalCharge) -> io::Result<()>,
) -> io::Result<()> {
    let mut connection = authenticated_meter_connection(stream, producer_uid, timeout)?;
    let request = read_meter_frame(&mut connection)?;
    let charge = meter::FinalCharge::decode_bound(&request, namespace)
        .map_err(|_| io::ErrorKind::InvalidData)?;
    let response = charge_frame(charge.attempt(), charge.usage(), namespace)
        .map_err(|_| io::ErrorKind::InvalidData)?;
    connection.control.remaining()?;
    persist(&charge)?;
    connection.write_all(response.as_bytes())
}

/// Submit a producer-verified final charge over an already connected
/// installation-owned socket. Check the meter UID before sending and
/// require an exact acknowledgment. An error can leave a committed charge.
pub fn submit_meter_charge(
    stream: UnixStream,
    meter_uid: u32,
    timeout: Duration,
    attempt: TransportAttempt<'_>,
    usage: Usage,
) -> io::Result<()> {
    submit_charge(stream, meter_uid, timeout, attempt, usage, None)
}

/// Submit a producer-verified charge and require acknowledgment from the
/// configured meter namespace.
pub fn submit_bound_meter_charge(
    stream: UnixStream,
    meter_uid: u32,
    timeout: Duration,
    attempt: TransportAttempt<'_>,
    usage: Usage,
    namespace: &str,
) -> io::Result<()> {
    submit_charge(stream, meter_uid, timeout, attempt, usage, Some(namespace))
}

fn submit_charge(
    stream: UnixStream,
    meter_uid: u32,
    timeout: Duration,
    attempt: TransportAttempt<'_>,
    usage: Usage,
    namespace: Option<&str>,
) -> io::Result<()> {
    let mut connection = authenticated_meter_connection(stream, meter_uid, timeout)?;
    let request =
        charge_frame(attempt, usage, namespace).map_err(|_| io::ErrorKind::InvalidInput)?;
    connection.write_all(request.as_bytes())?;
    connection.write_all(b"\n")?;
    connection.stream.shutdown(Shutdown::Write)?;
    let mut response = Vec::new();
    connection
        .take((MAX_METER_BYTES + 1) as u64)
        .read_to_end(&mut response)?;
    if response != request.as_bytes() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(())
}

fn charge_frame(
    attempt: TransportAttempt<'_>,
    usage: Usage,
    namespace: Option<&str>,
) -> Result<String, meter::ProtocolError> {
    match namespace {
        Some(namespace) => meter::bound_charge(attempt, namespace, Some(usage)),
        None => meter::final_charge(attempt, usage),
    }
}

fn authenticated_meter_connection(
    stream: UnixStream,
    peer_uid: u32,
    timeout: Duration,
) -> io::Result<Connection<'static>> {
    let control = Control {
        deadline: deadline(timeout).map_err(|_| io::ErrorKind::InvalidInput)?,
        cancellation: None,
        timed_out: None,
    };
    if socket_peercred(&stream)?.uid.as_raw() != peer_uid {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    stream.set_nonblocking(true)?;
    Ok(Connection { stream, control })
}

fn read_meter_frame(connection: &mut Connection<'_>) -> io::Result<Vec<u8>> {
    let mut request = Vec::new();
    connection
        .take((MAX_METER_BYTES + 2) as u64)
        .read_to_end(&mut request)?;
    // The request is a single LF-terminated frame followed by write EOF.
    // Refuse any trailing bytes or incomplete prefix before querying storage.
    if request.pop() != Some(b'\n') || request.contains(&b'\n') {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(request)
}

fn integer(value: u64) -> io::Result<Value> {
    meter::integer(value).ok_or_else(|| io::ErrorKind::InvalidInput.into())
}

fn exchange<'a>(
    peer: &LocalPeer,
    control: Control<'a>,
    message: Map,
) -> io::Result<Connection<'a>> {
    let mut connection = Connection::open(peer, control)?;
    let message = Value::Obj(message).to_json_text();
    connection.write_all(message.as_bytes())?;
    connection.write_all(b"\n")?;
    connection.stream.shutdown(Shutdown::Write)?;
    Ok(connection)
}

#[derive(Clone, Copy)]
struct Control<'a> {
    deadline: Instant,
    cancellation: Option<&'a AtomicBool>,
    timed_out: Option<&'a Cell<bool>>,
}

impl Control<'_> {
    fn remaining(self) -> io::Result<Duration> {
        if self
            .cancellation
            .is_some_and(|flag| flag.load(Ordering::Acquire))
        {
            return Err(io::ErrorKind::ConnectionAborted.into());
        }
        self.deadline
            .checked_duration_since(Instant::now())
            .filter(|remaining| !remaining.is_zero())
            .ok_or_else(|| {
                if let Some(timed_out) = self.timed_out {
                    timed_out.set(true);
                }
                io::ErrorKind::TimedOut.into()
            })
    }

    fn wait(self, fd: &impl std::os::fd::AsFd, interests: PollFlags) -> io::Result<()> {
        let mut fds = [PollFd::new(fd, interests)];
        loop {
            let remaining = self.remaining()?.min(IO_POLL_INTERVAL);
            let timeout = Timespec {
                tv_sec: 0,
                tv_nsec: remaining.subsec_nanos().into(),
            };
            match poll(&mut fds, Some(&timeout)) {
                Ok(0) | Err(Errno::INTR) => continue,
                Ok(_) => return Ok(()),
                Err(error) => return Err(error.into()),
            }
        }
    }
}

struct Connection<'a> {
    stream: UnixStream,
    control: Control<'a>,
}

impl<'a> Connection<'a> {
    fn open(peer: &LocalPeer, control: Control<'a>) -> io::Result<Self> {
        control.remaining()?;
        let address = SocketAddrUnix::new(peer.socket.as_str())?;
        let fd = socket_with(
            AddressFamily::UNIX,
            SocketType::STREAM,
            SocketFlags::NONBLOCK | SocketFlags::CLOEXEC,
            None,
        )?;
        match connect(&fd, &address) {
            Ok(()) => {}
            Err(Errno::INPROGRESS) => {
                control.wait(&fd, PollFlags::OUT)?;
                socket_error(&fd)??;
            }
            Err(error) => return Err(error.into()),
        }
        control.remaining()?;
        if socket_peercred(&fd)?.uid.as_raw() != peer.uid {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        Ok(Self {
            stream: UnixStream::from(fd),
            control,
        })
    }
}

impl Read for Connection<'_> {
    fn read(&mut self, output: &mut [u8]) -> io::Result<usize> {
        loop {
            self.control.remaining()?;
            match self.stream.read(output) {
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    self.control.wait(&self.stream, PollFlags::IN)?;
                }
                result => return result,
            }
        }
    }
}

impl Write for Connection<'_> {
    fn write(&mut self, input: &[u8]) -> io::Result<usize> {
        loop {
            self.control.remaining()?;
            match self.stream.write(input) {
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    self.control.wait(&self.stream, PollFlags::OUT)?;
                }
                result => return result,
            }
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        self.stream.flush()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        os::unix::net::UnixListener,
        path::PathBuf,
        sync::{atomic::AtomicUsize, mpsc},
        thread,
    };

    use writ_model_contract::Proposal;

    use crate::stream::{Limits, Stream};

    struct TestSocket(PathBuf);

    impl TestSocket {
        fn bind() -> (Self, UnixListener) {
            static SEQUENCE: AtomicUsize = AtomicUsize::new(0);
            let path = std::env::temp_dir().join(format!(
                "writ-model-{}-{}",
                std::process::id(),
                SEQUENCE.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir(&path).unwrap();
            let listener = UnixListener::bind(path.join("peer.sock")).unwrap();
            (Self(path), listener)
        }

        fn peer(&self) -> LocalPeer {
            LocalPeer {
                socket: self
                    .0
                    .join("peer.sock")
                    .into_os_string()
                    .into_string()
                    .unwrap(),
                uid: rustix::process::geteuid().as_raw(),
            }
        }
    }

    impl Drop for TestSocket {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    const ATTEMPT: TransportAttempt<'static> = TransportAttempt {
        request_id: "req",
        provider_id: "provider",
        sequence: 1,
    };

    const LIMIT: Usage = Usage {
        input_tokens: 8,
        output_tokens: 6,
    };

    fn within_second() -> Control<'static> {
        Control {
            deadline: Instant::now() + Duration::from_secs(1),
            cancellation: None,
            timed_out: None,
        }
    }

    #[test]
    fn authenticates_peer_before_exposing_request() {
        let (socket, listener) = TestSocket::bind();
        let mut peer = socket.peer();
        peer.uid ^= 1;
        let outcome = exchange(&peer, within_second(), lookup_message(ATTEMPT).unwrap());
        assert_eq!(
            outcome.err().unwrap().kind(),
            io::ErrorKind::PermissionDenied
        );
        let (mut client, _) = listener.accept().unwrap();
        let mut input = Vec::new();
        client.read_to_end(&mut input).unwrap();
        assert!(input.is_empty());
    }

    const SCOPE: Scope<'static> = Scope {
        tenant: "tenant",
        project: "project",
    };

    fn configured(socket: &TestSocket) -> Config {
        let config = format!(
            r#"{{"version":1,"providers":[{{"id":"provider","model":"selected",
                 "socket":"{}","peer_uid":{},"capabilities":["text"]}}],
                 "policies":[{{"tenant":"tenant","project":"project","providers":["provider"]}}],
                 "meter":{{"socket":"/run/writ/unused.sock","peer_uid":{}}}}}"#,
            socket.peer().socket,
            socket.peer().uid,
            socket.peer().uid ^ 1
        );
        Config::load(config.as_bytes()).unwrap()
    }

    #[test]
    fn provider_receives_selected_model_and_streams_a_proposal() {
        let (socket, listener) = TestSocket::bind();
        let config = configured(&socket);
        let eligible = config.eligible(SCOPE, Capability::Text).unwrap();
        let provider = eligible[0];
        let server = thread::spawn(move || {
            let (mut client, _) = listener.accept().unwrap();
            let mut request_bytes = Vec::new();
            client.read_to_end(&mut request_bytes).unwrap();
            let request = json::parse(&request_bytes).unwrap();
            for (key, expected) in [
                ("model", Value::Str("selected".into())),
                ("tenant", Value::Str("tenant".into())),
                ("project", Value::Str("project".into())),
                ("prompt", Value::Str("synthetic\nprompt".into())),
                ("max_input_tokens", Value::Int(8)),
                ("max_output_tokens", Value::Int(6)),
            ] {
                assert_eq!(request.get(key), Some(&expected));
            }
            for frame in [
                r#"{"contract_version":"2.0","event_id":"one","request_id":"req","sequence":0,
                    "kind":"message_delta","text":"example"}"#,
                r#"{"contract_version":"2.0","event_id":"two","request_id":"req","sequence":1,
                    "kind":"usage","usage":{"input_tokens":8,"output_tokens":6}}"#,
                r#"{"contract_version":"2.0","event_id":"three","request_id":"req","sequence":2,
                    "kind":"completed"}"#,
            ] {
                client
                    .write_all(frame.replace('\n', "").as_bytes())
                    .unwrap();
                client.write_all(b"\n").unwrap();
            }
        });
        let handle = open_provider(
            provider,
            within_second(),
            SCOPE,
            ATTEMPT,
            LIMIT,
            &Request {
                task: Task::Code,
                prompt: "synthetic\nprompt",
                capability: Capability::Text,
            },
        )
        .unwrap();
        let output = Stream::new(
            "req",
            Capability::Text,
            Limits {
                bytes: 4096,
                events: 3,
                input_tokens: 8,
                output_tokens: 6,
            },
        )
        .consume_ndjson(handle, || false)
        .unwrap();
        assert_eq!(output.proposals, vec![Proposal::Text("example".into())]);
        assert_eq!(output.usage, LIMIT);
        server.join().unwrap();
    }

    #[test]
    fn meter_receives_only_attempt_identity_and_refuses_substitution() {
        for (id, accepted) in [("req", true), ("different", false)] {
            let (socket, listener) = TestSocket::bind();
            let server = thread::spawn(move || {
                let (mut client, _) = listener.accept().unwrap();
                let mut request = Vec::new();
                client.read_to_end(&mut request).unwrap();
                let mut response = lookup_message(ATTEMPT).unwrap();
                assert_eq!(json::parse(&request), Ok(Value::Obj(response.clone())));
                response.insert("request_id".into(), Value::Str(id.into()));
                response.insert("input_tokens".into(), Value::Int(8));
                response.insert("output_tokens".into(), Value::Int(6));
                client
                    .write_all(Value::Obj(response).to_json_text().as_bytes())
                    .unwrap();
            });
            let observed = lookup_charge(&socket.peer(), Duration::from_secs(1), ATTEMPT, None);
            if accepted {
                assert_eq!(observed.unwrap(), Some(LIMIT));
            } else {
                assert_eq!(observed.unwrap_err().kind(), io::ErrorKind::InvalidData);
            }
            server.join().unwrap();
        }
    }

    #[test]
    fn reconciles_after_restart_without_the_original_provider() {
        let (socket, listener) = TestSocket::bind();
        let meter = socket.peer();
        let settings = format!(
            r#"{{"version":1,"providers":[],"policies":[],
                "meter":{{"socket":"{}","peer_uid":{}}}}}"#,
            meter.socket, meter.uid
        );
        let server = thread::spawn(move || {
            for final_charge in [false, true, true] {
                let (mut client, _) = listener.accept().unwrap();
                let mut request = Vec::new();
                client.read_to_end(&mut request).unwrap();
                let mut response = lookup_message(ATTEMPT).unwrap();
                assert_eq!(json::parse(&request), Ok(Value::Obj(response.clone())));
                if final_charge {
                    response.insert("input_tokens".into(), Value::Int(8));
                    response.insert("output_tokens".into(), Value::Int(6));
                    client
                        .write_all(Value::Obj(response).to_json_text().as_bytes())
                        .unwrap();
                }
            }
        });
        for final_charge in [false, true, true] {
            let config = Config::load(settings.as_bytes()).unwrap();
            let result = config.reconcile_charge(ATTEMPT, Duration::from_secs(1));
            if final_charge {
                assert_eq!(result.unwrap(), LIMIT);
            } else {
                assert_eq!(result.unwrap_err().kind(), io::ErrorKind::InvalidData);
            }
        }
        server.join().unwrap();
    }

    #[test]
    fn invalid_charge_identity_and_deadline_are_refused_before_connecting() {
        let (socket, listener) = TestSocket::bind();
        listener.set_nonblocking(true).unwrap();
        let meter = socket.peer();
        let settings = format!(
            r#"{{"version":1,"providers":[],"policies":[],
                "meter":{{"socket":"{}","peer_uid":{}}}}}"#,
            meter.socket, meter.uid
        );
        let config = Config::load(settings.as_bytes()).unwrap();
        for (attempt, timeout) in [
            (
                TransportAttempt {
                    request_id: "",
                    ..ATTEMPT
                },
                Duration::from_secs(1),
            ),
            (
                TransportAttempt {
                    provider_id: "bad/provider",
                    ..ATTEMPT
                },
                Duration::from_secs(1),
            ),
            (
                TransportAttempt {
                    sequence: 0,
                    ..ATTEMPT
                },
                Duration::from_secs(1),
            ),
            (
                TransportAttempt {
                    sequence: u64::MAX,
                    ..ATTEMPT
                },
                Duration::from_secs(1),
            ),
            (ATTEMPT, Duration::ZERO),
        ] {
            assert_eq!(
                config
                    .reconcile_charge(attempt, timeout)
                    .unwrap_err()
                    .kind(),
                io::ErrorKind::InvalidInput
            );
        }
        assert_eq!(
            listener.accept().unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
    }

    #[test]
    fn generation_deadline_preserves_uncertain_charge() {
        let (socket, listener) = TestSocket::bind();
        let config = configured(&socket);
        let mut budget = TokenBudget::new("req", LIMIT);
        let cancelled = AtomicBool::new(false);
        let (release, hold_peer) = mpsc::channel();
        let server = thread::spawn(move || {
            let (_peer, _) = listener.accept().unwrap();
            hold_peer.recv_timeout(Duration::from_secs(2)).unwrap();
        });
        let mut observed = Vec::new();
        let result = config.run(
            ManagedRequest {
                scope: SCOPE,
                request: Request {
                    task: Task::Code,
                    prompt: "example",
                    capability: Capability::Text,
                },
                limits: Limits {
                    bytes: 4096,
                    events: 3,
                    input_tokens: 8,
                    output_tokens: 6,
                },
            },
            &mut budget,
            Duration::from_millis(250),
            Duration::from_millis(250),
            &cancelled,
            |charge| observed.push(charge),
        );
        release.send(()).unwrap();
        server.join().unwrap();
        assert_eq!(
            result,
            Err(RunError::DeadlineExceeded(ManagedFailure::Attempts(
                MeteredFailure::MeasurementUnavailable
            )))
        );
        assert_eq!(budget.remaining(), Usage::default());
        assert_eq!(
            observed,
            [ChargeObservation {
                attempt: ATTEMPT,
                measured: None
            }]
        );
    }

    #[test]
    fn every_uncertain_charge_is_reported_even_when_fallback_runs() {
        let (directory, listener) = TestSocket::bind();
        drop(listener);
        let missing = &directory.peer().socket;
        let fallback = directory.0.join("fallback.sock");
        let listener = UnixListener::bind(&fallback).unwrap();
        let config = format!(
            r#"{{"version":1,"providers":[
                 {{"id":"unavailable","model":"test","socket":"{missing}",
                   "peer_uid":{0},"capabilities":["text"]}},
                 {{"id":"fallback","model":"test","socket":"{1}",
                   "peer_uid":{0},"capabilities":["text"]}}],
                 "policies":[{{"tenant":"tenant","project":"project",
                                "providers":["unavailable","fallback"]}}],
                 "meter":{{"socket":"{2}","peer_uid":{3}}}}}"#,
            directory.peer().uid,
            fallback.display(),
            directory.0.join("absent-meter.sock").display(),
            directory.peer().uid ^ 1
        );
        let config = Config::load(config.as_bytes()).unwrap();
        let server = thread::spawn(move || {
            let (mut peer, _) = listener.accept().unwrap();
            let mut request = Vec::new();
            peer.read_to_end(&mut request).unwrap();
            let request = json::parse(&request).unwrap();
            assert_eq!(
                request.get("provider_id").and_then(Value::as_str),
                Some("fallback")
            );
            assert_eq!(request.get("attempt").and_then(Value::as_int), Some(2));
        });
        let mut budget = TokenBudget::new(
            "req",
            Usage {
                input_tokens: 16,
                output_tokens: 12,
            },
        );
        let mut observed = Vec::new();
        let result = config.run(
            ManagedRequest {
                scope: SCOPE,
                request: Request {
                    task: Task::Review,
                    prompt: "example",
                    capability: Capability::Text,
                },
                limits: Limits {
                    bytes: 4096,
                    events: 3,
                    input_tokens: 8,
                    output_tokens: 6,
                },
            },
            &mut budget,
            Duration::from_secs(1),
            Duration::from_secs(1),
            &AtomicBool::new(false),
            |charge| observed.push(charge),
        );
        server.join().unwrap();
        assert_eq!(
            result,
            Err(RunError::Managed(ManagedFailure::Attempts(
                MeteredFailure::MeasurementUnavailable
            )))
        );
        assert_eq!(
            observed,
            [
                ChargeObservation {
                    attempt: TransportAttempt {
                        provider_id: "unavailable",
                        ..ATTEMPT
                    },
                    measured: None,
                },
                ChargeObservation {
                    attempt: TransportAttempt {
                        provider_id: "fallback",
                        sequence: 2,
                        ..ATTEMPT
                    },
                    measured: None,
                },
            ]
        );
        assert_eq!(budget.remaining(), Usage::default());
    }

    #[test]
    fn stalled_peer_is_interrupted_by_cancellation_or_deadline() {
        for cancel in [false, true] {
            let (socket, listener) = TestSocket::bind();
            let cancelled = AtomicBool::new(false);
            let (receiving, accepted) = mpsc::channel();
            thread::scope(|threads| {
                let reader = threads.spawn(|| {
                    let control = Control {
                        deadline: Instant::now() + Duration::from_millis(250),
                        cancellation: Some(&cancelled),
                        timed_out: None,
                    };
                    let mut connection =
                        exchange(&socket.peer(), control, lookup_message(ATTEMPT).unwrap())
                            .unwrap();
                    let mut byte = [0];
                    receiving.send(()).unwrap();
                    connection.read(&mut byte).unwrap_err().kind()
                });
                let (_peer, _) = listener.accept().unwrap();
                accepted.recv_timeout(Duration::from_secs(1)).unwrap();
                if cancel {
                    cancelled.store(true, Ordering::Release);
                }
                let expected = if cancel {
                    io::ErrorKind::ConnectionAborted
                } else {
                    io::ErrorKind::TimedOut
                };
                assert_eq!(reader.join().unwrap(), expected);
            });
        }
    }
}
