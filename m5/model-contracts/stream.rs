//! Offline managed-provider response validation. The caller supplies decoded
//! transport frames, an approved request ID and the limits for one attempt.

use std::{
    collections::HashSet,
    io::{self, BufRead},
};

use writ_agent_runner_stub::{AgentRunner, RoutingFailure};
use writ_kernel::json::{Map, Value};
use writ_model_contract::{Capability, Egress, Proposal, Request, Scope};

use crate::tool_event::{
    correlate, decode_tool_object, field, parse_object, valid_optional_metadata, ToolEventError,
    MAX_EVENT_BYTES,
};

#[derive(Clone, Copy)]
pub struct Limits {
    pub bytes: usize,
    pub events: u32,
    pub input_tokens: u64,
    pub output_tokens: u64,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Usage {
    pub input_tokens: u64,
    pub output_tokens: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Failure {
    Malformed,
    Correlation,
    Duplicate,
    Budget,
    Incomplete,
    AfterTerminal,
    Cancelled,
    ProviderError,
    Transport,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Completed {
    pub proposals: Vec<Proposal>,
    pub usage: Usage,
}

/// Request-wide token allowance shared by primary and fallback attempts.
/// Unknown usage consumes the attempt's full reservation.
pub struct TokenBudget<'a> {
    request_id: &'a str,
    attempts: u64,
    remaining: Usage,
    exceeded: bool,
    journal: Option<Box<dyn ReservationJournal + 'a>>,
}

impl<'a> TokenBudget<'a> {
    pub fn new(request_id: &'a str, allowance: Usage) -> Self {
        Self {
            request_id,
            attempts: 0,
            remaining: allowance,
            exceeded: false,
            journal: None,
        }
    }

    /// The caller first durably claims the unique request ID in this journal.
    pub fn with_journal(
        request_id: &'a str,
        allowance: Usage,
        journal: impl ReservationJournal + 'a,
    ) -> Self {
        Self {
            journal: Some(Box::new(journal)),
            ..Self::new(request_id, allowance)
        }
    }

    pub(crate) fn request_id(&self) -> &'a str {
        self.request_id
    }

    pub fn has_reservation_journal(&self) -> bool {
        self.journal.is_some()
    }

    pub(crate) fn meter_namespace(&self) -> Option<&str> {
        self.journal
            .as_ref()
            .and_then(|journal| journal.meter_namespace())
    }

    pub fn remaining(&self) -> Usage {
        self.remaining
    }

    fn reserve(
        &mut self,
        provider_id: &'a str,
        limit: Usage,
    ) -> Result<TransportAttempt<'a>, MeteredFailure> {
        if self.exceeded || !limit.fits_within(self.remaining) {
            return Err(MeteredFailure::InsufficientAllowance);
        }
        let sequence = self
            .attempts
            .checked_add(1)
            .ok_or(MeteredFailure::InsufficientAllowance)?;
        let attempt = TransportAttempt {
            request_id: self.request_id,
            provider_id,
            sequence,
        };
        if let Some(journal) = self.journal.as_mut() {
            journal.reserve(attempt, limit).map_err(|_| {
                self.exceeded = true;
                self.remaining = Usage::default();
                MeteredFailure::AccountingUnavailable
            })?;
        }
        self.attempts = sequence;
        self.remaining.input_tokens -= limit.input_tokens;
        self.remaining.output_tokens -= limit.output_tokens;
        Ok(attempt)
    }

    fn settle(
        &mut self,
        attempt: TransportAttempt<'_>,
        limit: Usage,
        measured: Usage,
    ) -> Result<Usage, MeteredFailure> {
        if let Some(journal) = self.journal.as_mut() {
            journal.record_final(attempt, measured).map_err(|_| {
                self.exceeded = true;
                self.remaining = Usage::default();
                MeteredFailure::AccountingUnavailable
            })?;
        }
        if !measured.fits_within(limit) {
            self.remaining = Usage::default();
            self.exceeded = true;
            return Err(MeteredFailure::MeasurementExceedsReservation);
        }
        self.remaining.input_tokens += limit.input_tokens - measured.input_tokens;
        self.remaining.output_tokens += limit.output_tokens - measured.output_tokens;
        Ok(measured)
    }
}

/// Request-side accounting. A successful reservation must be durable and
/// exclusive to this dispatch. Final readings come from the independent meter.
pub trait ReservationJournal {
    /// Identity of the independent meter ledger bound when the request was claimed.
    fn meter_namespace(&self) -> Option<&str> {
        None
    }

    fn reserve(&mut self, attempt: TransportAttempt<'_>, limit: Usage) -> io::Result<()>;

    fn record_final(&mut self, attempt: TransportAttempt<'_>, measured: Usage) -> io::Result<()>;
}

impl<T: ReservationJournal + ?Sized> ReservationJournal for &mut T {
    fn meter_namespace(&self) -> Option<&str> {
        (**self).meter_namespace()
    }

    fn reserve(&mut self, attempt: TransportAttempt<'_>, limit: Usage) -> io::Result<()> {
        (**self).reserve(attempt, limit)
    }

    fn record_final(&mut self, attempt: TransportAttempt<'_>, measured: Usage) -> io::Result<()> {
        (**self).record_final(attempt, measured)
    }
}

/// Identity furnished to the transport and trusted meter for one reservation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TransportAttempt<'a> {
    pub request_id: &'a str,
    pub provider_id: &'a str,
    pub sequence: u64,
}

/// Final usage from the independent meter for its recorded attempt.
pub struct MeterReading<'a> {
    pub attempt: TransportAttempt<'a>,
    pub usage: Usage,
}

impl Usage {
    fn fits_within(self, limit: Self) -> bool {
        self.input_tokens <= limit.input_tokens && self.output_tokens <= limit.output_tokens
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MeteredFailure {
    StreamAlreadyStarted,
    InvalidAttempt,
    InsufficientAllowance,
    AccountingUnavailable,
    Stream(Failure),
    MeasurementUnavailable,
    MeasurementMismatch,
    MeasurementExceedsReservation,
    ReportMismatch,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ManagedFailure {
    Routing(RoutingFailure),
    NoEligibleProvider,
    Attempts(MeteredFailure),
}

pub struct ManagedRequest<'a> {
    pub scope: Scope<'a>,
    pub request: Request<'a>,
    pub limits: Limits,
}

/// Try eligible bindings in configured order, sharing one request-wide allowance.
/// The transport receives the approved destination before it can access the prompt.
/// It owns destination enforcement, including redirects, and interruption of blocked I/O.
pub fn consume_managed_ndjson<'a, R: BufRead>(
    runner: &AgentRunner<'a>,
    input: ManagedRequest<'_>,
    budget: &mut TokenBudget<'a>,
    mut open: impl FnMut(TransportAttempt<'a>, Egress<'a>, Usage, &Request<'_>) -> io::Result<R>,
    mut cancelled: impl FnMut() -> bool,
    mut independently_measure: impl FnMut(TransportAttempt<'a>) -> Option<MeterReading<'a>>,
) -> Result<Completed, ManagedFailure> {
    let providers = runner
        .eligible_providers(input.scope, input.request.capability)
        .map_err(ManagedFailure::Routing)?;
    consume_eligible_ndjson(
        providers.map(|provider| (provider.id, provider.egress, input.limits)),
        input.request,
        budget,
        |attempt, provider, limit, request| {
            open(attempt, provider, limit, request).map_err(|_| Failure::Transport)
        },
        &mut cancelled,
        &mut independently_measure,
    )
}

/// The production adapter passes only routes already resolved against its
/// trusted configuration. Each eligible route applies its prepared limits
/// and shares the same request budget.
pub(crate) fn consume_eligible_ndjson<'a, P, R: BufRead>(
    providers: impl Iterator<Item = (&'a str, P, Limits)>,
    request: Request<'_>,
    budget: &mut TokenBudget<'a>,
    mut open: impl FnMut(TransportAttempt<'a>, P, Usage, &Request<'_>) -> Result<R, Failure>,
    mut cancelled: impl FnMut() -> bool,
    mut independently_measure: impl FnMut(TransportAttempt<'a>) -> Option<MeterReading<'a>>,
) -> Result<Completed, ManagedFailure> {
    let mut failure = ManagedFailure::NoEligibleProvider;
    for (provider_id, provider, limits) in providers {
        let result = Stream::new(budget.request_id(), request.capability, limits)
            .consume_metered_transport(
                budget,
                provider_id,
                |attempt, limit| open(attempt, provider, limit, &request),
                &mut cancelled,
                &mut independently_measure,
            );
        match result {
            Ok(output) => return Ok(output),
            Err(error) => {
                failure = ManagedFailure::Attempts(error);
                if matches!(
                    error,
                    MeteredFailure::Stream(Failure::Cancelled)
                        | MeteredFailure::InvalidAttempt
                        | MeteredFailure::AccountingUnavailable
                        | MeteredFailure::MeasurementExceedsReservation
                ) {
                    break;
                }
            }
        }
    }
    Err(failure)
}

pub struct Stream<'a> {
    request_id: &'a str,
    capability: Capability,
    limits: Limits,
    event_ids: HashSet<String>,
    call_ids: HashSet<String>,
    bytes: usize,
    sequence: u32,
    usage: Option<Usage>,
    usage_is_current: bool,
    proposals: Vec<Proposal>,
    text: String,
    completed: bool,
    failure: Option<Failure>,
}

impl<'a> Stream<'a> {
    pub fn new(request_id: &'a str, capability: Capability, limits: Limits) -> Self {
        Self {
            request_id,
            capability,
            limits,
            event_ids: HashSet::new(),
            call_ids: HashSet::new(),
            bytes: 0,
            sequence: 0,
            usage: None,
            usage_is_current: false,
            proposals: Vec::new(),
            text: String::new(),
            completed: false,
            failure: None,
        }
    }

    /// Reserve allowance before opening the transport for a fresh stream. Settle the attempt
    /// even if response decoding fails, since failed requests can incur usage.
    /// The independent meter must report the recorded attempt identity and
    /// final counts in the configured units. The caller supplies a trusted
    /// unique request ID and the selected provider binding.
    /// Proposals are returned only when the validated report and meter agree.
    pub fn consume_metered_ndjson<R: BufRead>(
        self,
        budget: &mut TokenBudget<'a>,
        provider_id: &'a str,
        open: impl FnOnce(TransportAttempt<'a>, Usage) -> io::Result<R>,
        cancelled: impl FnMut() -> bool,
        independently_measure: impl FnOnce(TransportAttempt<'a>) -> Option<MeterReading<'a>>,
    ) -> Result<Completed, MeteredFailure> {
        self.consume_metered_transport(
            budget,
            provider_id,
            |attempt, limit| open(attempt, limit).map_err(|_| Failure::Transport),
            cancelled,
            independently_measure,
        )
    }

    fn consume_metered_transport<R: BufRead>(
        self,
        budget: &mut TokenBudget<'a>,
        provider_id: &'a str,
        open: impl FnOnce(TransportAttempt<'a>, Usage) -> Result<R, Failure>,
        mut cancelled: impl FnMut() -> bool,
        independently_measure: impl FnOnce(TransportAttempt<'a>) -> Option<MeterReading<'a>>,
    ) -> Result<Completed, MeteredFailure> {
        if let Some(failure) = self.failure {
            return Err(MeteredFailure::Stream(failure));
        }
        if self.sequence != 0 {
            return Err(MeteredFailure::StreamAlreadyStarted);
        }
        if self.request_id.is_empty()
            || self.request_id != budget.request_id()
            || provider_id.is_empty()
        {
            return Err(MeteredFailure::InvalidAttempt);
        }
        if cancelled() {
            return Err(MeteredFailure::Stream(Failure::Cancelled));
        }
        let limit = Usage {
            input_tokens: self.limits.input_tokens,
            output_tokens: self.limits.output_tokens,
        };
        let attempt = budget.reserve(provider_id, limit)?;
        let response = match open(attempt, limit) {
            Ok(input) => self.consume_ndjson(input, &mut cancelled),
            Err(failure) => Err(failure),
        };
        let was_cancelled = response == Err(Failure::Cancelled) || cancelled();
        let measured = match independently_measure(attempt) {
            None => Err(MeteredFailure::MeasurementUnavailable),
            Some(reading) if reading.attempt != attempt => Err(MeteredFailure::MeasurementMismatch),
            Some(reading) => budget.settle(attempt, limit, reading.usage),
        };
        if was_cancelled || cancelled() {
            return Err(MeteredFailure::Stream(Failure::Cancelled));
        }
        let measured = measured?;
        let response = response.map_err(MeteredFailure::Stream)?;
        if response.usage != measured {
            return Err(MeteredFailure::ReportMismatch);
        }
        Ok(response)
    }

    /// Consume one LF-terminated ModelEvent JSON object per line from a
    /// normalized, authenticated provider response. Bound partial line
    /// buffering before copying bytes. A transport error or partial last
    /// line prevents output release even after a completion event.
    ///
    /// The adapter owns I/O deadlines and cancellation of blocked reads.
    /// This method observes cancellation before and after each read.
    pub fn consume_ndjson(
        mut self,
        mut input: impl BufRead,
        mut cancelled: impl FnMut() -> bool,
    ) -> Result<Completed, Failure> {
        if let Some(failure) = self.failure {
            return Err(failure);
        }
        let mut line = Vec::new();
        loop {
            if cancelled() {
                return Err(Failure::Cancelled);
            }
            let chunk = input.fill_buf();
            if cancelled() {
                return Err(Failure::Cancelled);
            }
            let available = chunk.map_err(|_| Failure::Transport)?;
            if available.is_empty() {
                return if line.is_empty() {
                    self.finish()
                } else {
                    Err(Failure::Incomplete)
                };
            }
            if self.completed {
                return Err(Failure::AfterTerminal);
            }
            let line_limit = MAX_EVENT_BYTES.min(self.limits.bytes.saturating_sub(self.bytes));
            let remaining = line_limit.saturating_sub(line.len());
            let candidate = &available[..available.len().min(remaining + 1)];
            let delimiter = candidate.iter().position(|byte| *byte == b'\n');
            let frame_bytes = delimiter.unwrap_or(candidate.len());
            if frame_bytes > remaining || self.sequence >= self.limits.events {
                return Err(Failure::Budget);
            }
            line.extend_from_slice(&available[..frame_bytes]);
            input.consume(frame_bytes + usize::from(delimiter.is_some()));
            if delimiter.is_some() {
                self.push(&line)?;
                line.clear();
            }
        }
    }

    /// Consume bounded JSON frames through authenticated transport EOF. A
    /// rejected frame latches the failure and prevents release of all output.
    pub fn push(&mut self, frame: &[u8]) -> Result<(), Failure> {
        if let Some(failure) = self.failure {
            return Err(failure);
        }
        let result = self.accept(frame);
        self.failure = result.err();
        result
    }

    pub fn cancel(&mut self) {
        if self.failure.is_none() {
            self.failure = Some(Failure::Cancelled);
        }
    }

    /// Release proposals only after valid completion, usage and transport EOF.
    pub fn finish(self) -> Result<Completed, Failure> {
        if let Some(failure) = self.failure {
            return Err(failure);
        }
        let usage = self
            .usage
            .filter(|_| self.completed && self.usage_is_current)
            .ok_or(Failure::Incomplete)?;
        let mut proposals = self.proposals;
        if self.capability == Capability::Text {
            let proposal = Proposal::Text(self.text.into());
            if !proposal.conforms_to(Capability::Text) {
                return Err(Failure::Malformed);
            }
            proposals.push(proposal);
        } else if proposals.is_empty() {
            return Err(Failure::Incomplete);
        }
        Ok(Completed { proposals, usage })
    }

    fn accept(&mut self, frame: &[u8]) -> Result<(), Failure> {
        if self.completed {
            return Err(Failure::AfterTerminal);
        }
        let bytes_left = self.limits.bytes.saturating_sub(self.bytes);
        if frame.len() > MAX_EVENT_BYTES
            || frame.len() > bytes_left
            || self.sequence >= self.limits.events
        {
            return Err(Failure::Budget);
        }
        let event = parse_object(frame).ok_or(Failure::Malformed)?;
        let sequence = i64::from(self.sequence);
        let (kind, event_id) =
            correlate(&event, self.request_id, sequence).map_err(event_failure)?;
        if !self.event_ids.insert(event_id.to_owned()) {
            return Err(Failure::Duplicate);
        }
        match kind {
            "message_delta" if self.capability == Capability::Text => {
                if !valid_optional_metadata(&event, &["text"]) {
                    return Err(Failure::Malformed);
                }
                let text = field(&event, "text").ok_or(Failure::Malformed)?;
                self.text.push_str(text);
                self.usage_is_current = false;
            }
            "tool_call_proposal" if self.capability == Capability::StructuredTools => {
                let event =
                    decode_tool_object(&event, self.request_id, sequence).map_err(event_failure)?;
                if !self.call_ids.insert(event.call_id) {
                    return Err(Failure::Duplicate);
                }
                self.proposals.push(event.proposal);
                self.usage_is_current = false;
            }
            "usage" => self.record_usage(&event)?,
            "completed" => {
                if !valid_optional_metadata(&event, &["finish_reason"])
                    || !optional_text(&event, "finish_reason")
                {
                    return Err(Failure::Malformed);
                }
                if matches!(event.get("finish_reason"), Some(Value::Str(reason)) if reason != "success")
                {
                    return Err(Failure::ProviderError);
                }
                self.completed = true;
            }
            "provider_error" => {
                if !valid_optional_metadata(&event, &["error_code", "retryable"])
                    || !optional_text(&event, "error_code")
                    || !matches!(
                        event.get("retryable"),
                        None | Some(Value::Null | Value::Bool(_))
                    )
                {
                    return Err(Failure::Malformed);
                }
                return Err(Failure::ProviderError);
            }
            _ => return Err(Failure::Malformed),
        }
        self.bytes += frame.len();
        self.sequence += 1;
        Ok(())
    }

    fn record_usage(&mut self, event: &Map) -> Result<(), Failure> {
        if !valid_optional_metadata(event, &["usage"]) {
            return Err(Failure::Malformed);
        }
        let usage = event
            .get("usage")
            .and_then(Value::as_obj)
            .ok_or(Failure::Malformed)?;
        let tokens = |key| match usage.get(key) {
            Some(Value::Int(count)) => u64::try_from(*count).map_err(|_| Failure::Malformed),
            _ => Err(Failure::Malformed),
        };
        // No floating point cost input is trusted in this token-budget contract.
        if usage.keys().any(|key| match key.as_str() {
            "input_tokens" | "output_tokens" => false,
            "estimated_cost_usd" => usage.get(key) != Some(&Value::Null),
            _ => true,
        }) {
            return Err(Failure::Malformed);
        }
        let input_tokens = tokens("input_tokens")?;
        let output_tokens = tokens("output_tokens")?;
        if input_tokens > self.limits.input_tokens || output_tokens > self.limits.output_tokens {
            return Err(Failure::Budget);
        }
        let previous = self.usage.unwrap_or_default();
        if input_tokens < previous.input_tokens || output_tokens < previous.output_tokens {
            return Err(Failure::Malformed);
        }
        self.usage = Some(Usage {
            input_tokens,
            output_tokens,
        });
        self.usage_is_current = true;
        Ok(())
    }
}

fn optional_text(event: &Map, key: &str) -> bool {
    matches!(event.get(key), None | Some(Value::Null | Value::Str(_)))
}

fn event_failure(error: ToolEventError) -> Failure {
    match error {
        ToolEventError::Oversized => Failure::Budget,
        ToolEventError::UnexpectedEvent => Failure::Correlation,
        ToolEventError::Malformed | ToolEventError::InvalidProposal => Failure::Malformed,
    }
}

#[cfg(test)]
#[path = "stream_tests.rs"]
mod tests;
