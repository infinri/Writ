# Control Center: management API architecture

The management plane has an installed CLI, scoped owner interfaces and a loopback HTTPS Control Center. This page records the architectural requirements and parity targets. [Implemented interfaces](../interfaces/README.md) · [Management-plane decision](../decisions/ADR-0007-control-center-management-plane.md)

## Components

~~~mermaid
flowchart LR
  UI[Control Center web UI, optional] --> MS[Management service]
  CLI[writ CLI admin commands] --> MS
  MS -->|read-only views| Audit[(Security audit store)]
  MS -->|read-only views| Ledger[(Operational ledger)]
  MS -->|read| Telemetry[(Metrics, traces, logs)]
  MS -->|publish request| Registry[Policy and contract registry]
  MS -->|approve or deny request| Approval[Approval service]
  MS --> Knowledge[Knowledge service]
  MS --> Memory[Memory service]
  MS --> AdminSvc[Admin services: tenants, users, keys, backups]
  Kernel[Kernel] -->|pulls signed bundles| Registry
  Kernel -->|emits| Audit
  Kernel -->|emits| Telemetry
~~~

The diagram shows the design boundary. Management dispatches to the responsible owner. INV-27 requires kernel decisions to remain independent of management availability.

## API conventions

Installed clients use operation-specific JSON envelopes and the HTTPS gateway exposes family routes. See the reference for authentication, scope, request examples, response formats and actual HTTP status codes. [Core CLI and API reference](../interfaces/README.md)

The product design calls for versioned contracts, bounded pagination, auditable mutations, preview and idempotency. Each operation defines its revision and confirmation fields and limits. A uniform HTTP conflict, retry or job protocol remains a design goal. [Lifecycle semantics](lifecycle-semantics.md) · [Management contracts](../contracts/management/)

## Resource groups

The [management family table](../interfaces/README.md#management-families) lists the implemented routes.

## Essential operations

CC-G14 specifies parity for the following user tasks. Each needs a successful exercise of the applicable CLI and HTTPS operations in the selected profile. [Paired operation inventory](../../m9/test_browser_management.py)

1. Health and status of all components.
2. Search and show audit events, decisions, effects and their explanations; export with integrity proof; verify an export offline.
3. List, show, approve, deny and revoke approval requests (approval still requires step-up human authentication).
4. Validate, simulate, publish, activate, deactivate, roll back and retire policy bundles.
5. Browse and inspect core and scoped custom contracts, validate examples, and administer the custom-contract lifecycle.
6. Install, verify, inspect, enable, disable and upgrade Capability Packs, and show their history. Show adapter coverage.
7. Import, reindex, archive and delete knowledge sources; show reconciliation reports.
8. Show, supersede, archive and delete memories.
9. Create and archive projects; manage users and roles; rotate and revoke keys.
10. Backup, restore, run migrations, produce a redacted diagnostics bundle.

## Hot-path isolation

These are design requirements. The conventional workload checks decision equivalence and timing for its tested profile. A stable release needs a strict passing result on the selected source. [CC-SEC-01 qualification](../implementation/V2-PUBLIC-DEVELOPMENT.md#experimental-main-and-cc-sec-01)

- The kernel decision path imports no management module and opens no connection to the management service.
- Audit and telemetry are written by the kernel and broker into their own stores; the management service reads them through read-only views or replicas.
- Management queries run with bounded time, rows and memory and, for SQLite, on a separate read connection so they cannot hold the write lock the broker needs.
- Acceptance: kill or overload the management service while the parity and broker suites run; decisions are identical and kernel p95 stays within run-to-run variance (CC-SEC-01).

## Transport

The local operator invokes the installed management client directly. The browser uses a loopback TLS gateway bound to an admitted human session. Deployment owners provision TLS, identity, credentials and backing services. The broader enterprise deployment and assurance requirements remain profile-specific. [Transport reference](../interfaces/README.md#https-management-api) · [Installed gateway configuration](../../m9/management/README.md#installed-policy-identity-and-browser-access)
