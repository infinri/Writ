# HostAdapter draft fixtures (M5b-01 and M5b-04)

The proposed schemas cover [advisory host observations](../../docs/contracts/proposed/host-event.schema.json), [coverage evidence](../../docs/contracts/proposed/host-coverage.schema.json) and [decision mapping](../../docs/contracts/proposed/host-outcome.schema.json). D-045 M5-D7/M5-D9/M5-D10 and M5-INTERFACES J-2/J-6 govern the boundary. These synthetic contract fixtures establish portability for the declared cases. Live host coverage remains open.

## Observation and effect paths

The service derives the mode from the operation. A `host.event` is advisory. The registered protected effect path is a separate `effect.request` operation. Its typed inputs must be normalized service-side and checked through the broker. The observation schema cannot be used for effect ingress. Event IDs correlate observations and carry no session or request authority.

Before parsing, enforce the J-2 64 KiB control frame limit, measured in bytes. Use the kernel's strict JSON parser, then schema and operation-specific validation. The schema's character lengths are structural bounds. For identity labels enforce the service's 256-byte limit. Diagnostic input is untrusted data. A registered handler explicitly reads and validates the fields it needs. It never passes the input object through as an ActionRequest, grant or approval. Invalid framing may result in a generic error and a closed connection before an outcome exists.

Before sending any request, clients verify the configured service UID with J-2 peer credentials. Keep connected descriptors private to the client. The service obtains scope, principal, role and adapter identity from the configured connection binding. It generates a connection session ID and keeps authoritative agent and parent session IDs null until trusted delegation exists. Copy host claims only into `host_asserted`, with the event's host version and tool name recorded there as diagnostic values. The closed ActionRequest 2.0 contract currently keeps these labels alongside the sealed request with their digest. A change to request or proof encoding needs versioned review.

Clients may display advisory outcomes only as observations. The label for an unregistered tool is `ungoverned`. For an effect request, registration misses deny with no dispatch. Malformed and oversized inputs and unavailable hosts also fail closed. `continue_in_broker` denotes that only the broker may continue its protected execution, including its use-time checks. A native permission prompt or host approval never satisfies Writ's authenticated approval. Workflow transitions continue to require the dedicated transition path and current acceptance evidence. A claimed identity never selects a grant, establishes delegation or satisfies separation-dependent checks.

## Coverage and portability

A coverage row is scoped to the host version and environment of its test. Record what the interceptor actually observed or prevented, and include intermittent, unsupported and bypassed cases. Report duplicate observations or conflicting rows during review. Coverage rows never participate in operation routing or permission decisions. Promote fixture rows to observed evidence only after the pinned-host trial verifies them.

The portability matrix is a set of independent adapter acceptance cases. Feed the same operation through each adapter and compare the ActionRequest and Decision under the same test-owned connection, clock, state and kernel policy. Record host diagnostics separately. Preserve Unicode path bytes and use the adapter's approved descriptor-based target resolution for real filesystem checks. No adapter attempts a side effect to establish equivalence.

Run the focused contract checks with `python3 -m unittest discover -s docs/contracts/proposed -p test_host_adapter_contract.py`.

## Nonprivileged normalization

The standalone Rust test interface has separate Claude Code and generic CLI modules. The advisory functions consume bounded raw JSON and project the event phase and path for matched write observations. Claude-shaped fixtures use the documented hook field layout. The generic CLI shape is local to these fixtures. Write contents, native approval choices and identity assertions do not enter the projection. [Claude Code hooks reference](https://code.claude.com/docs/en/hooks#pretooluse-input)

The protected functions recognize separate synthetic `writ_fs_create` and `create-file` inputs. They produce inert create-only proposals with an exact target path, source path, snapshot ID, manifest digest and content digest. They share the existing strict parser and input cap but map fields and validate target paths independently. The Claude module takes a trusted configured path prefix. Both enforce J-7 lexical target limits. Source paths use the storage syntax for printable ASCII and snapshot IDs use `snap-` followed by a lowercase digest in hex. The service must still apply its configured limits and verify snapshot scope and membership. Target resolution remains the protected adapter's job.

The Rust outcome projection takes an operation mode and either a broker decision status or an adapter refusal. It produces the proposed display record, including the advisory label for broker decisions, the ungoverned label for advisory adapter refusals, and blocked dispositions for governed adapter refusals. The fixture compares all supported mappings and the shared portability examples. The projection carries no permit or dispatch authority.

Run the Rust checks from the Writ root with the pinned toolchain.

```bash
source m1/tools/env.sh
host_check=$(mktemp -d)
cargo build --locked --target-dir "$host_check" -p writ-kernel -p writ-rpc
rustc --edition=2021 -D warnings --test m5/host-contracts/lib.rs \
  -L "dependency=$host_check/debug/deps" \
  --extern "writ_kernel=$host_check/debug/libwrit_kernel.rlib" \
  --extern "writ_rpc=$host_check/debug/libwrit_rpc.rlib" \
  -o "$host_check/host-contract-tests"
"$host_check/host-contract-tests"
```

The paired kernel tests feed each normalizer's proposal through the same test-owned scope, snapshot fixture, clock, state revision and policy. They compare canonical ActionRequests and complete kernel Decisions for the covered cases. A callback counts allowed test dispatches. Intake refusals, mismatched snapshot fields, policy denial, approval requirements and policy unavailability leave both counters at zero. Protected tool registration, service sealing, effect dispatch and live host coverage remain open.

## Command-line and delegation draft contracts

The generic CLI accepts `create-file --target PATH --source PATH --snapshot ID --manifest DIGEST --content DIGEST --idempotency-key KEY`. Each flag takes one value and is required exactly once. The parser accepts direct OS arguments, requires UTF-8 without replacement, preserves Unicode bytes, and shares the generic JSON adapter's lexical checks. It returns the same inert proposal as the generic JSON adapter for common inputs. The CLI command and normalized Claude proposal both borrow into the shared typed create-only transport request. The command-line source path also meets the MCP path limits, and the key uses at most 200 printable non-space ASCII bytes. The authenticated client can frame the typed proposal. The reciprocal closed decoder refuses extra fields and local shape errors and is available for reviewed ingress composition. The service still routes only the protected runner envelope. Installed command dispatch, trusted endpoint selection and governed create-only service integration remain pending.

The `writ-delegation-chain/2` draft derives root-to-leaf membership from one trusted lifecycle-store snapshot, starting at the exact service-admitted connection binding. Each record binds tenant, project, principal and agent to its session generation and the exact parent session generation. Reissued session IDs cannot replace the admitted connection or an ancestor. Missing, ambiguous, inactive, cyclic and cross-scope chains yield `Unavailable`. The draft limit is 32 members with labels bounded to 256 bytes. The canonical SHA-256 fingerprint commits to the version, scope, member order and each member binding. The versioned issuer proof and SQLite use-time lookup bind this fingerprint to the separately sealed request and exact issuer generation. The [lifecycle journal](DURABLE-DELEGATION.md) documents owner-fenced writes and the remaining approval, grant and promotion integration. Requests still report `delegation_chain: unavailable` through the current service, and no ancestor grant is inherited.

### Installed client transport prerequisite

J-2 requires the client to authenticate the configured service UID from
`SO_PEERCRED` before sending an effect proposal. The reference units currently
use systemd's `Accept=no` activation with `SocketUser=writ`. On Linux the
returned credentials describe the process that called `listen`. In a
disposable local probe the listener ran as UID 0 and changed the socket
inode's owner to UID 65533 before listening. A connecting client observed
peer UID 0 and inode UID 65533. Confirm the actual peer identity on the
pinned systemd deployment before selecting the installed transport. If it is
the system manager, J-2 and J-8 need a reviewed mechanism that authenticates
the service while preserving restart ownership. The offline recording-peer
test covers a listener owned and created by the expected UID.

`writ-rpc::effect::EffectReply` provides the closed receipt/error decoder
shared with the MCP shim. The CLI treats an uninterpretable response after submission as an uncertain
outcome. The operator can check scoped receipt status before deciding whether
to retry.

The command runner in [command.rs](command.rs) composes the generic argument
parser with the existing authenticated client. It accepts a separate
`receipt-status --idempotency-key KEY` command and retains the original key
when a create reply is lost. It opens one connection per valid command through
the installation's connector. Invalid arguments never invoke the connector.
A missing status is an observation only and never triggers a retry.
The command result uses the closed `writ-host-command-result/1` report.
Exit code 0 indicates a receipt or a completed status exchange, which can
report a missing or failed effect. Code 1 reports a connection, pre-submission
or readback failure, code 2 an invalid command, and code 3 an uncertain
submission with the exact key retained for readback.
Conventional CI runs the [one-shot executable](COMMAND.md) against a recording
peer and exercises an unbound build. Installed endpoint selection and governed
service dispatch require the pinned listener disposition and the task
dependencies above.

### Advisory hook executable

Build the hook against the same locked kernel and RPC libraries as the
normalizer tests. From the repository root, with the pinned toolchain and
`host_check` created by the commands above:

```bash
rustc --edition=2021 -D warnings --crate-name writ_host_adapter --crate-type lib \
  m5/host-contracts/lib.rs -L "dependency=$host_check/debug/deps" \
  --extern "writ_kernel=$host_check/debug/libwrit_kernel.rlib" \
  --extern "writ_rpc=$host_check/debug/libwrit_rpc.rlib" \
  -o "$host_check/libwrit_host_adapter.rlib"
rustc --edition=2021 -D warnings m5/host-contracts/hook.rs \
  -L "dependency=$host_check/debug/deps" \
  --extern "writ_host_adapter=$host_check/libwrit_host_adapter.rlib" \
  --extern "writ_kernel=$host_check/debug/libwrit_kernel.rlib" \
  -o "$host_check/writ-claude-hook"
python3 m5/host-contracts/test_hook.py "$host_check/writ-claude-hook"
```

Stage the binary and Claude Code settings fragment together, using the
absolute paths selected for the reviewed installation:

```bash
m5/host-contracts/package-hook.sh "$host_check/writ-claude-hook" \
  /opt/writ/bin/writ-claude-hook /srv/writ/project "$host_check/advisory-bundle"
```

The new directory contains `writ-claude-hook` and `registration.json`.
The operator installs the binary at the selected absolute path and keeps
the registration in settings the agent cannot edit.

The fragment registers exact `Write` matchers for `PreToolUse` and
`PermissionRequest` with a two-second host deadline. Review and merge the
fragment into the installation-owned settings using the pinned host procedure.
The generator does not edit existing host settings. The hook projects one
bounded stdin payload into a single advisory JSON diagnostic on stderr. Only
the phase and lexical project-relative path are reported. Project scope comes
from the installed registration. The hook discards malformed, unsupported and
out-of-root input, writes no stdout and exits successfully for observations.
It performs no host RPC, filesystem operation or authorization decision.
Keep diagnostics in approved evidence because they can contain project paths.
Pinned-host validation must confirm hook invocation, deadline and stderr
handling before counting a coverage row.
