# Observability, evidence and audit contracts

**Goal:** every authorization and effect is explainable without turning observability into a permission source.

## Two distinct channels

**Operational audit (durable):** request, principal proof reference, policy bundle SHA, state revision, decision, approval grant reference, effect intent, receipt and reconciliation outcome. Must be written/committed as part of the relevant authorization/effect transaction; audit unavailability on privileged path is a blocking error.

**Diagnostic telemetry (best effort):** spans, host latency, retrieval scores, memory hit ratios, module health and benchmark counters. Telemetry failure must not convert a DENY into ALLOW, leak secrets or block safe read-only operations unnecessarily.

## Minimum trace

~~~text
host_event_received
  -> adapter.normalized
  -> policy.bundle_resolved
  -> kernel.decision (status, policy_version, rule_ids)
  -> approval.requested / grant.consumed (if applicable)
  -> broker.intent_reserved
  -> adapter.effect_dispatched
  -> broker.receipt_recorded OR broker.reconciliation_required
  -> host.response_sent
~~~

Common attributes: trace_id, request_id, tenant_id, project_id, action.kind, resource.hash (not raw secrets), policy_sha, state_revision, decision.status, broker.attempt_id. Never log grant plaintext, full credentials, secret-bearing source contents, private prompts by default or cross-tenant PII into common metrics.

## Metrics and SLO partitions

- Kernel deterministic decision p50/p95/p99, reject rates, policy cache hit.
- Adapter invocation and normalization failures, unsupported capability count.
- Broker effect success/failure/unknown, idempotency collision, receipt backlog.
- Approval pending/expired/consumed/revoked, unauthorized-replay refusal count.
- Retrieval query latency/quality/abstention, index refresh generation and memory RSS.
- Graph query latency, cache invalidation, neighbor scope filtering, cross-tenant deny.
- Crash/restart recovery duration, audit chain continuity and operator intervention.

## Incident procedure

Stop new privileged effects on loss of trusted policy, approval ledger or broker. Inspect durable effect intents, reconcile UNKNOWN before retry, invalidate compromised grants, verify audit linkage and restore unaffected tenant operations. See [incident and recovery](../operations/incident-and-recovery.md).

## Evidence levels

Claim as **implemented** only with source path + commit; **verified** only with reproducible test/log; **benchmarked** only with hardware/workload version and results; **planned** when only docs exist. Every website diagram displays planning status until verified.

### Local service trace export

The installed runner route can send best-effort OpenTelemetry traces using OTLP/HTTP JSON.
Set `WRIT_OTLP_LOCAL=1` in the service environment and provide an installation-owned
receiver accepting `POST /v1/traces` at `/run/writ-telemetry/otlp.sock`. Its parent
directory must be root-owned and unwritable by group and other users. Scope the
receiver's storage and access to the deployment's telemetry policy. By default export
is off. No outbound network connection or new runtime dependency is required.

The service measures host receipt and response, normalization, policy access, kernel
decision, approval recording, reservation or replay, dispatch, effect application and
receipt persistence when those stages execute. Request and resource identifiers are
scoped digests. A retry has its own root span under the same scoped trace ID when
the host repeats its trace ID. The worker queue holds at most 32 batches. A full queue,
collector failure or process shutdown can lose spans. A missing span cannot establish
that an effect succeeded, failed or never ran. Use the durable receipt for that decision.

For metrics, submit the usual scoped `control.metrics` request to
`writ-manage-local operations DB CREDENTIAL --otlp`. Its stdout is an OTLP JSON
metrics request suitable for an operator-controlled receiver. The gauges describe
the requested measurement window and omit unavailable latency and resource values.
The CLI applies the same authorization and observer-generation checks as the dashboard.

The browser management gateway uses the same opt-in and protected socket for
authenticated calls to installed owners, including knowledge retrieval, Recall,
graph queries, approvals, and operations. Each span measures one owner invocation
and reports its exit status, an allowlisted operation, and hashed scope identifiers.
IDs are generated independently of browser inputs. A bounded worker exports
these spans asynchronously and drops them when the collector cannot keep up.
