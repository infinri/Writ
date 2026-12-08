# Model adapters (M5b-05)

This standalone Rust workspace contains the shared model contract, the agent-side runner, a local text stub, a hosted structured-tool stub and the optional Linux managed-model runtime. The main workspace has no dependency on these crates. The external-host path takes no model binding. The managed path uses a locally configured tenant and project policy. Before any adapter receives a prompt, the runner checks the configured provider ID, residency, capability and exact egress endpoint. It repeats the same checks at each fallback and refuses incomplete scope, missing or ambiguous policy bindings and duplicate provider IDs. A hosted binding requires an approved endpoint. The model request carries only task, prompt and capability.

Synthetic coding, research and review tasks produce text or tool proposals. Providers can return owned generated data. The deterministic stubs use fixed values. Proposals carry no authorization decisions, grants, permits or receipts. The tests cover incompatible output and providers that lack eligibility, including forbidden endpoint and region. The boundary test calls the actual kernel with existing golden fixtures while the model is unavailable and after it offers a tool proposal. Allow, deny, approval-required and unavailable decisions remain identical. The test uses no model SDK or network. [M5 start plan](../../docs/implementation/M5-START-PLAN.md)

Run the fixtures from the Writ root with the pinned Rust toolchain.

```bash
source m1/tools/env.sh
test_dir=$(mktemp -d)
manifest=m5/model-contracts/Cargo.toml
model_debug="$test_dir/model/debug"
cargo fetch --manifest-path "$manifest" --locked
cargo test --manifest-path "$manifest" --target-dir "$test_dir/model" --workspace --locked --offline
cargo build --manifest-path "$manifest" --target-dir "$test_dir/model" --workspace --locked --offline
cargo build --locked -p writ-kernel --target-dir "$test_dir/target"
rustc --edition=2021 -D warnings --test m5/model-contracts/kernel_boundary.rs \
  -L "dependency=$test_dir/target/debug/deps" -L "dependency=$model_debug/deps" \
  --extern "writ_kernel=$test_dir/target/debug/libwrit_kernel.rlib" \
  --extern "writ_model_contract=$model_debug/libwrit_model_contract.rlib" \
  --extern "writ_agent_runner_stub=$model_debug/libwrit_agent_runner_stub.rlib" \
  --extern "writ_model_stub_b=$model_debug/libwrit_model_stub_b.rlib" \
  -o "$test_dir/kernel-boundary-tests"
"$test_dir/kernel-boundary-tests"
```

The fixture runner and the optional runtime share eligibility and stream validation.

The fixture runner also exposes a caller-local attempt observer for diagnostic
projections. It reports the configured provider ID and outcome for each
eligible provider actually consulted, including fallback after provider failure
or incompatible output. It omits prompt text, endpoint and proposal payload.

The fixture validates the proposal before reporting success. Text proposals must contain bounded visible content. Structured tools use decoded, named string arguments and three closed schemas. `inspect_source` accepts one bounded relative `path`, `suggest_search` one bounded `query`, and `inspect_diff` one bounded `selection`. A provider response with an unknown tool, missing or repeated argument, wrong argument name, extra argument, or invalid value can fall back only to another eligible provider. Provider bindings determine fallback order. A production transport must enforce the byte limit and validate wire types before constructing the decoded proposal, preserve duplicate-key refusal at decode time, and use the production tool registry.

The offline boundary suite also decodes the tool-proposal subset of [ModelEvent 2.0](../../docs/contracts/model-event.schema.json). It accepts the required envelope and one call with the three defined call fields, plus any known top-level optional fields set to JSON null, enforcing the event byte cap before parsing both JSON layers, exact correlation with the expected request and sequence, strict unique keys, decoded string argument types, and the same closed local schemas as the runner. It checks fallback from a malformed wire event to an eligible valid provider. The single-event decoder continues to refuse populated metadata and call extensions outside that subset.

The same offline suite exercises a request-scoped stream consumer for managed providers. It requires consecutive sequences starting at zero and rejects repeated event and tool-call IDs, payloads outside the requested capability, excess per-event or cumulative bytes, and excess event counts. It accumulates text deltas or validated tool proposals and accepts cumulative input and output token counts within independently supplied ceilings. A final usage event must follow the last delta or proposal. The caller may retrieve proposals only after completion and clean transport EOF. A malformed or trailing frame, missing usage or completion, cancellation, or provider error discards the proposals.

The stream accepts already-framed JSON or a buffered normalized response
with one LF-terminated ModelEvent JSON object per line. The NDJSON reader
checks byte, line, and event ceilings before retaining a partial frame.
It requires clean transport EOF after completion and discards all output
on cancellation, a broken read, an unterminated final line, or trailing
data. The underlying adapter owns deadlines and interruption of blocked
I/O. The stream treats provider usage as a reported count. Adapters must map only documented successful completion to the normalized event, omit or null the finish reason, or supply the exact normalized reason `success`. Raw provider terminal reasons are refused. The metered entry point reserves separate input and output allowances before opening a transport. All attempts for one request share that budget, including fallback. The transport receives the reserved limits and the same request ID, provider ID and attempt sequence supplied to the independent meter. The meter returns its recorded identity with the final counts. Missing or mismatched measurements consume the full reservation. An independently measured failed attempt still consumes its measured usage, and exceeding either reserved limit closes the request budget. The stream releases successful proposals only after final measured counts agree with the provider report. The trusted caller supplies a unique request ID, the selected provider binding and a meter using the configured counting units. The hosted transport is described below. The deployed metering producer and installation integration remain pending. The offline consumer refuses structured-output objects and numeric cost metadata until their consumer and accounting contracts are defined.

The managed streaming entry point uses the same eligibility function as
the proposal runner. It passes each selected binding's exact configured
destination to the transport and preserves the request-wide budget across
primary and fallback attempts. Cancellation, an exceeded reservation or
insufficient remaining allowance stops fallback. The tests exercise this
composition through the normalized stream boundary.

## Managed Linux transport

`writ_managed_model::Config::load` reads at most 64 KiB of exact version 1
JSON from a source opened by the installation launcher. Pass only
installation-owned settings and an authenticated tenant/project scope. Neither
the model request nor the model response selects the socket, UID or model.

```json
{
  "version": 1,
  "providers": [
    {
      "id": "local-review",
      "model": "review-model",
      "socket": "/run/writ-model/review.sock",
      "peer_uid": 2401,
      "capabilities": ["text", "structured_tools"]
    }
  ],
  "policies": [
    {
      "tenant": "example",
      "project": "review",
      "providers": ["local-review"]
    }
  ],
  "meter": {
    "socket": "/run/writ-meter/usage.sock",
    "peer_uid": 2402
  }
}
```

A policy lists eligible provider IDs. The provider array supplies fallback
order. The runner authenticates the kernel-reported peer UID before sending
any bytes on an absolute filesystem Unix socket. The meter must use a
different socket and UID than each provider. This transport has no HTTP
connection or redirect handling. Provision the sockets in directories
controlled by the installation or their dedicated service owners. The
provider must be provisioned as local inference for that residency claim.

Each provider exchange sends one JSON line and closes the write half of the
socket. Its fields are `version`, `request_id`, `provider_id`, `attempt`,
`tenant`, `project`, `model`, `task`, `capability`, `prompt`,
`max_input_tokens` and `max_output_tokens`. The peer must enforce the supplied
token ceilings, normalize provider-specific output to the existing ModelEvent
NDJSON protocol, close the response after completion, and stop generation
when its peer disconnects. The runtime bounds request size and response
processing, observes cancellation during blocked I/O and shares a single
generation deadline among fallback attempts.

The independent meter receives one JSON line containing only `version`,
`request_id`, `provider_id` and `attempt`. It returns one JSON object
containing those exact fields plus `input_tokens` and `output_tokens`, then
closes the response. It must resolve the exact attempt from independently
recorded final charges. Give each generation request a globally unique ID
within the meter's namespace, including after restarts. The trusted caller
can retry a ledgered charge through `Config::reconcile_charge` using the
original attempt identity and the same meter namespace, even after the
provider leaves configuration. This opens only a meter connection. The
caller applies a verified reading idempotently to its accounting record.
The adapter keeps the original
reservation charged when the meter cannot provide a verified reading. A
deadline error preserves the final metering disposition, and the charge
observer retains the identities of earlier attempts when fallback runs.

The Linux client and wire protocol require an installation-provisioned
inference peer, an independent usage producer and a durable accounting caller.
The independent meter can use the isolated [SQLite final-charge store](meter_store.rs).
The store accepts a final charge from the trusted measurement writer and
commits it by the exact request, provider and attempt sequence. An identical
retry is idempotent and a conflicting count leaves the original charge in
place. A lookup validates the stored reply and separates an unavailable charge
from a measured zero. The offline boundary checks restart and readback through
the existing Linux client. On Linux, the installation can pass an accepted meter socket to
`Store::serve`. The handler checks the connecting UID before reading,
enforces a deadline and the request frame limit, and closes after one exact
lookup. The socket accepts read requests only. The installation owns the
socket and database, and the deployed writer still needs a separately
authenticated measurement source. Bind that source's charge to the exact
request, provider and attempt through a reviewed correlation mechanism.
The provider's SSE usage packet alone cannot produce a ledger charge.

The meter's separate producer ingress accepts one final charge per
connection. Use `Store::serve_ingest` with an accepted connection from the
installation's producer-only listener and its dedicated producer UID.
The sender calls `meter::submit_meter_charge` with its connected stream
and the expected meter UID. Both sides authenticate the kernel-reported
peer UID before receiving or sending accounting data. Keep the producer
listener and UID separate from inference and the read-only meter socket.

The sender provides one LF-terminated version 1 final-charge record and
closes its write half. The record contains the exact request ID, provider ID,
attempt sequence, input count and output count. A successful receipt echoes
the canonical record after the SQLite commit or exact replay. If a producer
loses the receipt, it can retry the same exact charge after the meter
restarts. Conflicting readings are refused and preserve the first
committed charge. The producer owns provider-source authentication and the
reviewed upstream attempt correlation.

For version 2 deployments, provision the meter database with the exact
installation namespace using `Store::attach_for_namespace`. The SQLite
file persists that identity and refuses to reopen under a different identity.
Use `submit_bound_meter_charge` on the producer-only socket with the same
namespace. Both lookup requests and producer submissions require the durable
meter namespace before querying or writing the charge ledger. Responses bind
the namespace and exact attempt. An authenticated missing reading has an
explicit identity-bearing response, so an empty or substituted response
leaves the charge unverified. Existing legacy databases keep the version 1
lookup and ingestion protocols through `Store::attach`.

## Durable requesting-side reservations

The separate SQLite boundary also exposes `ReservationStore`. Attach an
installation-owned on-disk database and call
`begin_for_meter(config, request_id, allowance)` with version 2 runtime settings.
The `meter.namespace` setting identifies the exact durable meter ledger and
must be unique to that ledger. The claim and the namespace commit in the same
transaction. Both managed transports require the journal namespace to match
version 2 settings before dispatch. Use the returned journal-backed budget
with the managed runtime. Version 1 settings and `begin` remain available for
existing callers. Each exact attempt
and its limits commit before generation opens a transport. Exact final usage
commits before the budget releases unused capacity or returns validated
output. A failed reservation prevents dispatch. A failed charge write prevents
reuse of the request budget.

After restart, `ReservationStore::pending_requests` discovers unsettled request IDs
for the configured meter directly from SQLite. Begin with an empty cursor,
request up to 128 IDs and continue after the last returned ID until the page
is empty. Repeat from the beginning on later passes for unresolved charges
and requests inserted behind the cursor. Call `ReservationStore::recover_pending` with the original
request ID, same meter configuration and a bounded page size and timeout.
Begin after sequence zero and continue after the last examined sequence
while the returned page indicates more attempts. The recovery call opens
only meter connections and commits each verified reading through the
existing exact-attempt reconciliation. It reports a peer that closes with
no reading separately from an unverified response. Both leave the reservation
pending. Restart from sequence zero on a subsequent reconciliation pass to
recheck unresolved attempts. A storage error may follow earlier committed
charges, which remain available through `reservations`.
An unclaimed request ID is a conflict. An empty page for a claimed request
means there are no pending attempts after the supplied sequence. Recovery
checks the stored namespace against installation-owned settings before any
meter connection. Existing requests without a namespace keep their original
reservations and can be reconciled with separately verified exact readings
through `reconcile`. They cannot acquire a namespace retroactively. Provision
a new namespace for each independent ledger, and retain the binding only when
moving the original ledger intact to another peer.
Claiming the original request again fails, including
when the prior process stopped before opening the transport. The caller owns
the request ID and must preserve it for readback. The SQLite boundary uses the
existing reviewed SQLite dependency and is exercised by the exact-source
offline CI tests.

## Hosted provider wire translation

The optional runtime also implements OpenAI Chat Completions request and
response translation. `openai::chat_completions_body` encodes one choice,
requests a final usage chunk, and sets the reserved output-token ceiling.
For tool requests it advertises the same closed proposal registry used by the
decoder. The caller must check the input-token ceiling in the configured
counting units before transmitting the body.

`openai::normalize_chat_completions` expects a successful response body for
the exact configured model ID and supports one `data:` line per SSE record.
It bounds raw bytes, records and line size, and validates cumulative output
through the existing ModelEvent consumer. It assembles indexed function
arguments, preserves order, and accepts `stop` for text and `tool_calls` for
tool proposals. It requires final usage, `[DONE]`, and clean body EOF before
returning bounded NDJSON. The translator's usage is the provider report.
The exact-attempt independent meter continues to govern settlement.

On Linux, `hosted::Hosted::run` couples that translator to HTTPS and the
existing scoped routing, durable request reservation and independent meter.
The installation supplies the exact DNS hostname, socket address, model,
residency, allowed capabilities, credential, and an absolute curl executable
path. The route must match the scope's approved endpoint. The HTTPS
exchange uses the configured socket address and verifies the bound hostname
with the installed trust store or an explicitly bound CA bundle. It disables
proxy discovery and curl startup configuration and refuses redirects. The
credential and body go through a private child input pipe. Responses require
HTTP 200, the SSE content type, clean transport completion and valid ModelEvent
translation. A single generation deadline applies across eligible fallback
routes, and cancellation interrupts blocked TLS and body I/O.

## Hosted installation inputs

Stage the curl executable with the SHA-256 obtained from the reviewed package
inputs. The script verifies the staged bytes before publishing a fresh bundle
with the executable and checksum file. Install the bundle in an
installation-controlled directory. Review the executable build, dynamic
runtime libraries and trust bundle for the target distribution.

```bash
m5/model-contracts/package-curl.sh "$reviewed_curl" "$reviewed_sha256" "$new_bundle"
```

When the installation uses a reviewed CA bundle, supply its source file and
expected SHA-256 as two additional arguments. This stages `ca.pem` alongside
curl, creates a read-only empty certificate directory, and verifies both
files against the checksum manifest before publication. Install the entire
directory under the installation administrator's ownership, including the
path ancestors. Point version 2 settings at both trust paths. On the reviewed
OpenSSL-backed curl profile, `--cacert` binds the bundle and `--capath` replaces
the compiled-in CA directory. Keep the installed directory empty. The runtime
refuses to open a provider connection if the directory is unavailable or
populated.

Pass a launcher-opened, non-secret settings file to
`hosted::Installation::load`. The example uses a reserved address and a
fixture model. The configured residency and destination need review on the
actual installation.

```json
{
  "version": 2,
  "curl": "/opt/writ/managed-https/curl",
  "providers": [
    {
      "id": "review-provider",
      "model": "review-model",
      "capabilities": ["text", "structured_tools"],
      "residency": "hosted_eu",
      "hostname": "provider.example",
      "address": "192.0.2.1:443",
      "ca_bundle": "/opt/writ/managed-https/ca.pem",
      "ca_directory": "/opt/writ/managed-https/empty-ca-directory"
    }
  ]
}
```

Version 1 settings use the prior trust behavior and omit `ca_directory`.
Those settings accept `null` for `ca_bundle` to use platform trust. An
explicit bundle in version 1 may add to platform trust, depending on the
curl build. The launcher calls `Installation::bind` with a resolver for
each exact provider ID and model ID. The resolver supplies the credential
and model-specific counter separately. Pass the resulting candidates and
the separately supplied scoped routing policy to `Hosted`, using
`Installation::curl` for the executable. Each eligible route still needs
its exact approved endpoint.

Version 3 uses the same explicit CA settings and requires a nonempty
`input_references` array for each provider. Each reviewed reference has
`capability`, `prompt`, `output_limit`, `expected_input_tokens`, and
`body_sha256` fields. Use non-sensitive prompts reviewed against the exact
provider endpoint and immutable model revision, with at least one reference
for each configured capability. Record `body_sha256` as the lowercase hex
SHA-256 of the UTF-8 request body returned by
`openai::chat_completions_body`, without an added newline. Deploy the reviewed
settings with the corresponding counter artifact. Binding re-encodes the
requests and verifies their digests and expected counts before returning any
routes. These startup checks verify the supplied references. The tokenizer
and framing review must separately establish the upper bound used for
arbitrary production inputs.

Stage an update at a fresh path and keep the prior verified directory.
Select matching curl and trust paths together in the installation's settings
before starting the updated runtime. Re-select the prior settings and
directory together for rollback. Recheck the target's dynamic runtime and
the prior curl's compatibility before rolling back across a system package
update.

On the glibc amd64 deployment profile, record a candidate runtime profile
after staging the package's authenticated curl and trust inputs on the target
base image. Run the inspection tool only with the package's reviewed
executable digest.

```sh
python3 -B m5/model-contracts/curl-runtime.py --bundle "$candidate_bundle" \
  observe --curl-sha256 "$reviewed_sha256" --ca-sha256 "$reviewed_ca_sha256" \
  > "$candidate_runtime_profile"
```

Review the observed interpreter and resolved library hashes against the
target image's authenticated package inputs. Record the reviewed profile
digest with the other release inputs. Pass the profile and its independent
digest to staging so a dependency mismatch prevents publication.

```sh
m5/model-contracts/package-curl.sh --runtime-profile "$reviewed_runtime_profile" \
  "$reviewed_runtime_profile_sha256" "$reviewed_curl" "$reviewed_sha256" \
  "$new_bundle" "$reviewed_ca" "$reviewed_ca_sha256"
```

For this profile, set the hosted installation’s `curl` path to the absolute
`curl-verified` launcher inside the published bundle and select its `ca.pem` and
`empty-ca-directory`. The launcher needs the target’s trusted /bin/sh, Python
3.11+ and GNU readelf. Before each invocation it verifies the profile digest
pinned during packaging, the executable, certificate bundle and load-time
libraries. It executes curl with the verified interpreter and the same library
search settings used for the trace. Curl receives the hosted transport’s
arguments and standard input. The verification tools receive no request data.

Repeat the readback with the independently retained profile after a system
package update and before selecting a rollback bundle.

```sh
python3 -B m5/model-contracts/curl-runtime.py --bundle "$installed_bundle" \
  verify "$reviewed_runtime_profile" --profile-sha256 "$reviewed_runtime_profile_sha256"
```

The profile covers the load-time ELF dependencies on a trusted, unchanged
distribution image. Observation uses GNU `readelf` and does not invoke the
candidate or its loader. Verification authenticates the profile, curl,
interpreter and every transitive library before asking the verified loader
to list dependencies with controlled search settings. Run verification with
system package updates paused, and keep the reviewed paths and ancestors under
the installation administrator's control. The installed TLS rehearsal covers
the native service invocation, TLS modules loaded at runtime and the target
package chain of trust.

Before committing a reservation, the runtime passes the exact serialized
body to the local `InputCounter` for the selected model, including model
message framing and tool schemas. Counting failure, zero for a framed
request and over-budget input preclude network I/O for that provider. A
successful counter supplies a provider-token upper bound, which also caps
the accepted provider report. Use `Provider::validate_input_references`
against reference vectors for the exact installed binding. It requires at
least one vector for each enabled request capability. The same encoder builds
the text and structured-tool bodies for verification and hosted requests.
The verifier reports the failed vector and counts without emitting the
prompt. Fixture counts exercise this path locally. Production still
requires selection of the provider, exact model revision and counting
implementation, plus reference measurements covering text, Unicode,
escaping, message framing and tool schemas.
