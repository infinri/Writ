# Production broker crash dependency

The verified base is `f3e17050858ceab69ac50559e536abec00b3c5d1`.

- `docs/implementation/TASKS.md` M5a-07 requires supervisor and broker death
  cleanup. M5a-12 depends on M5a-07 and requires the exact-SHA isolated job.
  M5a-11 explicitly says service runner composition waits for M5b-03.
  M5a-09 and the M5a gate review also defer service composition to M5b-03.
- `M5-START-PLAN.md` sections 9 and 10 and decision D-045 (M5-D1, D3, D4,
  D9 and D15) separate foundations and host integration, require one trusted
  ledger owner, and retain independently verified containment and crash
  cleanup. D-046 H-2 preserves the job identity and constrained launcher.
  D-047 keeps the reference and isolated VM evidence outstanding.
- ADR-0001 is accepted as target architecture and requires one broker
  execution authority. ADR-0008's requirement is owner-accepted and its ADR
  is approved in principle. It requires independent evidence tied to the
  exact artifact and support for the guarantee being asserted.
- J-11.6 and `service/src/sweep.rs` distinguish
  launcher death from client EOF on broker death. On broker restart, the
  sweep must observe an empty slice before removing owned source directories.
  A run left started remains uncertain. Only the operator disposition can
  end it. A new process must never restart that workload automatically.

**Approved disposition:** D-049 advances only the trusted composition to
M5a-07a. It is an explicit prerequisite for M5a-07 and M5a-12. Host
adapters, MCP, vendor hooks and session delegation stay in M5b.

The service composition now constructs the existing production
`RunnerAdapter` and `LauncherSandbox` over the owning service's ledger,
immutable snapshot store and clock. It binds the runner store to that
ledger and uses the service shutdown token, deployment proof and
successful startup sweep. The adapter still consumes the permit and
commits the durable start before dispatch. Launcher uncertainty produces
no completion record. The readiness withdrawal is sticky for the
lifetime of the service.

The composition registers the runner on the existing broker, passes the
same keyed permit and active policy authorities, and reconciles through
that instance before the serving callback. The operator registry is
scope-bound and read from a protected file. Runner key labels are
resolved only under the runner-attestation purpose and checked against
trusted time and ledger revocation on use.

## Production request authority

J-2 assigns `effect.request` and `host.event` to M5b. The daemon's
`Conn::host` accepts snapshot ingest and receipt status. Snapshot ingest
commits immutable bytes, and receipt status is a scoped read. The admin
endpoint handles readiness and key revocation, and the human approval
listener records decisions. None produces a runner request. The
`service::seal` library builds and verifies a request from an admitted
connection and its configured host binding. Its `VerifiedRequest` is the
type accepted by `Broker::execute`. The observed consumers of runner
execution are tests and the M3 line-adapter example. D-049 advances
composition while explicitly ruling out a new execute ingress. Library
availability, an approved registry entry, deployment readiness, and a
recorded approval do not independently authorize originating an effect.

The owner approved the D-049 amendment advancing only the `runner.evaluate`
subset of J-2 `effect.request` on the existing host socket. The service
accepts the exact control envelope `{"op":"effect.request","proposal":…}` in
its opt-in runner mode. The proposal requires a bound workflow resource
and an explicit nonnegative expected revision. The service seals it with
the identity derived from the admitted peer and configured binding. The
broker checks the expectation against the protected ledger while holding
the execution fence. The same normal route is required for the live
broker-death qualification.

The affected surfaces are the decision log, milestone and wire contracts,
service configuration and dispatch, and broker and ledger revision fencing.
The request is restricted to the closed `runner.evaluate`
action and preserve J-2 peer, frame, scope, deadline and idempotency
bindings. J-6 supplies identity from the admitted peer and configuration.
Ignore host assertions as authority. Derive the observed workflow
revision from the protected ledger, and refuse a concurrent revision
change before reservation or dispatch. The broker's policy evaluation
currently accepts a caller-supplied `StateRevision` before taking its
workflow lock. The SQL prerequisite check can return early when no state
prerequisites are configured. Cover that interleaving in a regression
test. Grant authority stays in the broker and its ledger, and command
bytes, environment, runtime profile, attestation key and snapshot must
resolve from protected sources. `effect.request` must never select a
different effect adapter or confer authority to write host files, submit
raw launcher requests, or administer the ledger. Test refusal of wrong
peer or scope, wrong action, stale state, absent or revoked authority and
unavailable launcher proof before qualifying a live request.

## Daemon composition

The runner-enabled daemon loads the protected runner store, command
registry, launcher pins and policy and reconciles before endpoint acceptors
start. The launcher authenticates the peer and checks pins during each
dispatch. The ordinary `--init` creates the runner store alongside the
ledger and snapshot store when runner mode is configured. The fresh-install
`--init-runner` mode additionally ingests a real snapshot and uses the
broker's validated, audited workflow administration API to install
acceptance requirements, mechanical evaluator entries and the revision-zero
workflow under one configured host binding.
The callback holds an exclusive composition guard on `Running` and
exposes reconciled status to in-process callers until the callback exits,
readiness is withdrawn, or shutdown starts. Share the same broker and
policy hold across requests, keep the launcher
termination token connected to daemon shutdown, and keep the ledger owner
until the execution workers exit. Reconciliation sees the primary adapter,
runner and filesystem roots together. Preserve the distinction between an
unavailable configured journal and an absent effect route so incomplete
evidence stays uncertain. Report current launcher readiness separately
from the deployment proof once a production handshake is wired. The
composition passes pinned Rust 1.99.1 formatting, workspace Clippy,
and the offline workspace and optimized launcher builds. The SQLite
crash regression verifies that a started runner is never replayed.
Full workspace tests still require the supported socket and filesystem
environment.

## Protected provisioning inputs

Use the disposable qualification guest and preserve the unverified
installation and its stores. The image recipe installs the real service
binary, systemd sockets, uid separation and original ingress and permit keys.
The runner configuration requires a current J-9 deployment report with
complete real probe results and matching static facts. The exact-source matrix now prepares that report from the admitted attempt's
live measurements. It requires all 44 paired J-9 rows in the pinned 48-row
manifest, including both desktop rows. The four standalone fault rows stay
outside proof assembly so production broker death can run after cutover.
The report includes the complete attempt binding and static facts observed
by the installed service binary as `writ`. Successful desktop and launcher
measurement remains a startup dependency of the governed broker scenario.

The ordinary image build runs `broker_fixture.py` from the exact tested
source after installing the advisory service configuration. It reads only
the installed release launcher's hello as `writ`, checks the installed
artifact digests and ceilings, and closes the launcher connection before
sending any request. The fixture writes these root-controlled inputs:

- `/etc/writ/service.governed.json`, a candidate `writ-service-config/1`
  based on the installed configuration. Preserve the existing peer binding
  and socket activation. Point the ledger and snapshot store at fresh paths
  in protected service-owned directories with no ACLs. These directories
  must have private mode, the actual `writ` owner and group, and root- or
  service-owned ancestry with no group or other write access. Bind the full
  deployment fact plan, `/etc/writ/readiness.governed.json` as its report
  path, a syntactically valid placeholder `sha256:` digest, and the
  `runner` settings path. The matrix replaces the placeholder with the
  computed report digest in a separate candidate. Keep the deployed
  binary and layout facts unchanged through cutover.
- Runner settings, `writ-service-runner/1`. Specify the already validated
  active policy for the single scope and `runner.evaluate` action, exact
  `pinned_hello`, `runtime_profile`, bounded launcher `limits` and
  `freshness_seconds`. The synthetic settings use a 20-second job wall
  limit and a 30-second governed request timeout. The job wall limit exceeds
  the eight-second liveness observation window and leaves room for the
  launcher's hello and exit deadlines.
- `/etc/writ/runner-commands.json`, the protected scope-bound command
  registry. Register a benign interruption program that writes the exact
  bytes `writ-production-broker-interrupt-v1\n` to `./m5a12-live` and
  then waits, and a separate benign successor program that exits
  successfully. Use the approved busybox runtime and leave the marker
  visible until the crash. Bind the two evaluators to the corresponding
  command digests and exact pinned environment digest.
- A `runner-attestation/<label>` key under the service key directory,
  generated using the same local key-file procedure as the ingress and
  permit keys. Both evaluator entries must resolve to currently active
  runner-attestation authority. Keep all key material in the protected
  service key directory.
- `/etc/writ/runner-provision.json`, contract `writ-runner-provision/1`
  with exactly `contract`, `tenant_id`, `project_id`, `workflow`,
  `requirements`, `evaluators`, `snapshot` and `initial_revision` set to
  integer zero. The `workflow` object
  contains `id`, `task_id` and `initial_state`. Supply validated
  mechanical evaluator registry entries and a mechanical criterion in the
  requirements. The snapshot is an object mapping relative paths to UTF-8
  file contents. The broker derives and persists the artifact identity.
- `/etc/writ/broker-qualification.json`, contract
  `writ-broker-qualification/1` with exactly `contract`, `tenant_id`,
  `project_id`, `original` and `successor`. Each proposal names the
  provisioned workflow and matching evaluator and criterion, with the
  explicit expected state revision `0` and a different idempotency key.
  Script bytes and authority fields stay in the protected configuration.

Use root-owned regular files under root-owned non-group/world-writable
ancestry. The exact-source build inputs must include the reviewed template,
policy, registry, provisioning manifest, and broker proposals. Keep each
protected qualifier input within 64 KiB. The build stages the candidate and
generates a fresh, service-private runner key. The active configuration
stays advisory, and no candidate store or readiness proof exists at this
stage. Discard the disposable build guest if fixture creation fails and
rebuild from the same pinned inputs. The readiness proof includes the
SHA-256 of the exact protected template, runner settings, command registry,
provisioning manifest and broker proposals. The matrix checks those files
again before cutover. Generate the runner-attestation key inside the
disposable guest. The matrix invokes
`deployment_report.prepare_governed_runner` after observing the paired
cases. It leaves the installed service advisory until the candidate report
is written, the report digest is pinned, and the existing service
initialization command succeeds as `writ`:

```sh
runuser -u writ -- /usr/local/libexec/writ/writ-serviced \
  --init-runner /etc/writ/runner-provision.json \
  --config /etc/writ/service.governed.pinned.json
```

After successful initialization it stops the advisory daemon and its
activation sockets, atomically installs the pinned candidate, and starts
the service with the same peer binding. A new real service PID must
announce `serving (governed)`. The subsequent broker observation checks the
startup sweep, reconciliation, retry refusal and durable successor
attestation. Initialization is create-new. On startup failure the
original advisory configuration is restored and the fresh candidate
state and diagnostics remain available. Use a new disposable candidate for
a retry. The active configuration, proof, and independent broker detail
are scoped to the disposable guest and approved attempt.

## Live acceptance

The guest matrix calls `broker_crash.py` once after ordinary launcher
checks. It invokes the installed `runner_client.py` as the real bound
agent UID for each RPC. The root observer reads the ledger and runner store
in read-only SQLite mode, correlates the peer-scoped receipt and permit to
the exact launcher unit, and pins the broker and workload identities with
pidfds. The sealed image and reviewed attempt must bind the provisioning
inputs and the observer code to the same source.

1. In the disposable qualification VM, admit a benign workload through the
   actual production process and observe that the original receipt,
   consuming permit, runner `started` record, launcher job and workload
   process match. Bind those observations to the attempt and exact artifact.
2. After an independent observer sees live execution, terminate only the
   broker process. Measure launcher EOF cleanup, verify the job cgroup and
   launcher workspace are gone, and observe the restarted broker sweep its
   original owned source directory after the slice empties.
3. The recovered runner record stays `started` without an attestation. The
   original receipt reaches `unknown_reconcile` with its permit binding
   unchanged. Retry the original admission and verify refusal and no second
   launcher job. Submit a separate fresh admission and verify completion
   under a different receipt and permit.

The service generates a new session id on reconnect, and the request
fingerprint binds that id. A retry on a new connection may therefore
produce `IDEMPOTENCY_CONFLICT`. Verify the original scoped receipt status
and absence of a new launcher job independently of the refusal. The
broker's exact-fingerprint restart regression separately checks
`RECONCILIATION_REQUIRED` for an unchanged request. Preserve both
behaviors without accepting caller-supplied session identity.

The observer requires the launcher journal's connection-loss cleanup
marker, the restarted daemon's startup sweep entry for the original source,
the absence of another launcher invocation during the retry, and a scoped
successor attestation under a new permit. Supervisor failure is a separate
scenario. This implementation still needs a governed live VM trial.
