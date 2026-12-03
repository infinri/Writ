# D-047 MCP candidate refresh (M5b-02)

**2026-11-17, recovery base `482129d7a6b05a89451d576f94da31d4fe23f857`. Adoption blocked.** D-047 approves Apache-2.0 for `rmcp` 3.9.0 specifically. It leaves the exact dependency gate, notices, SBOM and advisory requirements in force.

## Package and source

The live crates.io sparse index reports 3.9.0 as published 2026-11-05 16:07:10 UTC and non-yanked. Its checksum matches the cached registry archive. The archive includes Apache-2.0 `LICENSE` and identifies upstream commit `5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc`. [Registry index](https://index.crates.io/rm/cp/rmcp) · [Upstream source](https://github.com/modelcontextprotocol/rust-sdk/tree/5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc/crates/rmcp)

- Candidate declaration is `rmcp = { version = "=3.9.0", default-features = false, features = ["server", "transport-io"] }`. The exact activated rmcp features were `schemars,server,transport-async-rw,transport-io,uuid`. The server feature also enables the compile-time `pastey` macro internally. The candidate excludes `rmcp-macros`, child-process, HTTP, OAuth, SSE and client features.
- `build.rs` checks for both `.githooks` and `.git` two levels above the manifest. Only that branch executes `git config core.hooksPath .githooks` there. A normal registry cache meets neither condition. Build only the reviewed crates.io artifact using the established registry layout. The plain `stdio()` uses Tokio's blocking handles. The separate Linux `stdio_pipes()` implementation reopens descriptors through `/proc/self/fd` using `OpenOptions` with `O_NONBLOCK` and checks that they are FIFOs. The `fcntl` in that source file is a test helper.
- A scratch addition to the exact workspace lock built with Rust 1.99.1 and no production call sites. Its normal/build closure was 61 registry packages on the x86_64 Linux host and 85 across all targets. Every archive checksum matched its exact lock entry. The lock retained existing exact versions and added the four registry packages below. Review the newly built and dev-to-runtime edges as well as the new lock entries. The Linux delta identified in the earlier review is in [task2c-rmcp390-ws-review-linux.txt](task2c-rmcp390-ws-review-linux.txt).

| New registry package | License | SHA-256 |
| --- | --- | --- |
| rmcp 3.9.0 | Apache-2.0 | `d24a7e92f4bcaa36b97fa93c4fa7ca8f3e669eced949345b3462dba333c7f909` |
| pastey 0.2.3 | MIT OR Apache-2.0 | `2ee67f1008b1ba2321834326597b8e186293b049a023cdef258527550b9935b4` |
| schemars_derive 1.2.3 | MIT | `e1c3a92094fa7d61aa124645844facb6b554dfc797136d0f5fd1f890e2bffc69` |
| serde_derive_internals 0.30.0 | MIT OR Apache-2.0 | `f852137cce035d6a4df67ccce505ff6b3e9fd3a10e3e52b24dc71e650bb1a9bd` |

## Current advisory results

OSV batch queries for the exact 85 packages returned one hit, **Chrono 0.4.45, RUSTSEC-2026-0543 (informational, unmaintained)**. The advisory lists no fixed version. Chrono is a direct rmcp dependency with `now` and `serde` and is reached again through `schemars/chrono04`. Both edges activate in the candidate. Hold adoption for an approved dependency disposition or reviewed replacement. [OSV advisory](https://api.osv.dev/v1/vulns/RUSTSEC-2026-0543)

3.9.0 is the first version RustSec lists as patched for RUSTSEC-2026-0462. The affected Streamable HTTP client features are excluded from this server-only candidate. For adoption before 2026-11-19 16:07:10 UTC, document the D-032 security-fix age exception for selecting 3.9.0 over the affected 3.8.0 release. The exception covers release age and leaves the independent Chrono disposition open. [RustSec advisory](https://rustsec.org/advisories/RUSTSEC-2026-0462)

## Protocol and closure gates

Use the SDK stdio transport in the agent-side shim only. Set the returned server config protocol and the sole supported protocol version to `ProtocolVersion::V_2025_11_25`. A stand-alone probe built with the candidate features negotiated 2025-11-25 for an exact request and offered only 2025-11-25 for initialize requests proposing 2024-11-05 and 2026-07-28. Direct stateless `tools/list` and `server/discover` requests declaring 2026-07-28 returned unsupported version with the one pinned revision. Before any initialize exchange, the same stateless methods declaring 2025-11-25 succeeded. The SDK also documents that it may serve regular requests before receiving the initialized notification after a completed initialize response. **A version allow-list alone therefore does not pin the 2025-11-25 handshake.** Before an effect shim can be integrated, enforce the legacy lifecycle using the SDK’s typed transport or handlers and test that stateless opening messages, tool requests before initialization completes and unsupported versions cannot forward effects. Use the SDK for framing and negotiation. Treat transport identity and lifecycle flags as protocol data. Writ socket admission and broker approval checks govern effects. [Pinned protocol lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)

To reproduce the dependency review in a scratch copy of the recovery commit, add a temporary workspace binary named `mcp-candidate` at version `0.0.0` depending only on the declaration above and `tokio = { version = "=1.54.1", default-features = false, features = ["rt", "io-std", "time"] }`. Resolve from the existing lock with `cargo update --workspace` using the pinned toolchain. Inspect `cargo tree --locked -p mcp-candidate -e normal,build` with `--target x86_64-unknown-linux-gnu` and `--target all`, and inspect the inverse feature tree with `cargo tree --locked -p mcp-candidate -e normal,build,features --target all -i chrono`. Compare each package's registry archive with its lock checksum and rerun OSV on the selected versions. Resolution and inspection require no compilation.

Before adoption, review the actual final graph and feature unification, add per-member allow-list constraints and notices, generate the SBOM, and run the existing dependency gate. Assert that kernel, broker and service closures contain neither MCP packages nor model SDKs. The scratch graph and negotiation results are candidate evidence.

## Initialization investigation continued (2026-11-17)

The official registry metadata was refreshed through 3.11.0. Both 3.10.0 and 3.11.0 still declare a mandatory Chrono dependency. Disabling defaults and selecting the server/stdio features cannot remove that edge. Moving to either version would also require a new exact-version review and package licence decision. No replacement or advisory extension was adopted.

The [initialization candidate](../../../m5/mcp-contracts/README.md) is exercised independently with four local state tests and a scratch rmcp 3.9.0 typed handler. That handler refused tools/list before initialized, accepted it after initialized, and refused a stateless pinned-version tools/list. Full tools/call dispatch, cancellation and concurrent transport integration remain adoption requirements. The SDK continues to own framing, parsing and negotiation.

## Blocker resolution (2026-11-18)

The live sparse index lists 3.11.0 as the latest published release. Every stable, non-yanked version listed, including the three latest releases 3.9.0, 3.10.0 and 3.11.0, declares a mandatory normal dependency on Chrono. Upstream HEAD at `165f8fd514afb8f6d1be3e86260ee9abfce58541` still requires it on native and wasm targets. The `server` feature adds a second edge through `schemars/chrono04`. Disabling default features, omitting HTTP support or changing the target cannot remove both edges. [Registry index](https://index.crates.io/rm/cp/rmcp) · [Upstream manifest](https://github.com/modelcontextprotocol/rust-sdk/blob/165f8fd514afb8f6d1be3e86260ee9abfce58541/crates/rmcp/Cargo.toml)

Resolving the reviewed pin against baseline `083e22c35db139894f2bb378d1f4b4fa5ca286db` with Cargo 1.99.1 produced the same four new registry entries shown above and retained all baseline versions. The exact changed edges on existing lock entries are `schemars 1.2.3 → chrono 0.4.45, schemars_derive 1.2.3`, `tokio 1.54.1 → bytes 1.12.1`, and `tokio-util 0.7.20 → libc 0.2.191`. Linux selects `rmcp 3.9.0 → chrono 0.4.45` with `now, serde` and `rmcp 3.9.0 → schemars 1.2.3 → chrono 0.4.45` with `chrono04`. Archive hashes matched the lock for all 85 registry packages. The exact candidate fingerprints below use the commands above with the temporary member's absolute path, including its surrounding parentheses and leading space, removed from the tree outputs.

| Candidate evidence | Registry packages | SHA-256 |
| --- | --- | --- |
| Linux normal/build tree | 61 | `21b57b75b9eac94b05734ad63d894cc1c751a32f53cfff93068149f80d74be25` |
| All-target normal/build tree | 85 | `6b759f283b6491792fb45e9a2892f90f3d383e8ab2ff64c3785fbb900832c723` |
| All-target inverse Chrono feature tree | | `feb5f91fc86182ff4cc72569bf4c337ded862831feb16e9249510b2ce706a5b7` |
| Scratch lock | | `82ad5746d33c8e8654927f146a4f55a43ce62b3f7181a91dfaf7fb2ae19d8f1a` |

The live OSV batch returned one hit across the 85-package closure. RUSTSEC-2026-0543 is an informational maintenance advisory for every Chrono version and lists no patched release. It identifies maintenance exposure without identifying an exploitable vulnerability. RUSTSEC-2026-0462 is the separate Streamable HTTP client advisory fixed by rmcp 3.9.0. That client is excluded from the candidate. [Chrono advisory](https://rustsec.org/advisories/RUSTSEC-2026-0543.html) · [rmcp advisory](https://rustsec.org/advisories/RUSTSEC-2026-0462.html)

**Recommendation.** Keep M5b-02 adoption on hold and retain the existing lock graph. Shipping the exact 3.9.0 candidate above would compile unmaintained Chrono into the agent-side shim and fail the all-features gate under D-048. That path would require a separate owner decision about built dependencies and would still leave lifecycle, notices, SBOM and release gates open. Reopen dependency review when a published supported rmcp release removes both Chrono paths, or when the owner identifies a specific maintained alternative for review. No candidate was built or integrated during this refresh.

### Concrete lifecycle requirements for the next eligible candidate

Source review of 3.9.0 found that `serve_inner` spawns request and notification callbacks separately. A mutex around `Lifecycle` serializes callback execution but cannot preserve the order in which the SDK received those messages. A late callback for a pre-initialization tool could observe readiness from a later notification. The SDK also delays cancellation of in-flight handlers during EOF response draining. [Server startup and negotiation](https://github.com/modelcontextprotocol/rust-sdk/blob/5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc/crates/rmcp/src/service/server.rs#L551) · [Service dispatch and drain](https://github.com/modelcontextprotocol/rust-sdk/blob/5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc/crates/rmcp/src/service.rs#L1565)

- Use one lifecycle per connection. Enforce wire order at the SDK's sequential typed transport receive boundary or through an upstream ordered dispatch API. Advance only after the successful initialize response selecting 2025-11-25 has been sent and a subsequent typed initialized notification has arrived. Refuse pre-ready tool messages even if their callbacks run later. Close on duplicate lifecycle messages, shutdown and disconnect before the SDK drains responses. Confirm how the eligible SDK exposes terminal protocol failures. The 3.9.0 async stdio decoder handles some malformed frames internally before returning the next typed message. [SDK transport contract](https://github.com/modelcontextprotocol/rust-sdk/blob/5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc/crates/rmcp/src/transport.rs#L125) · [Async stdio receive](https://github.com/modelcontextprotocol/rust-sdk/blob/5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc/crates/rmcp/src/transport/async_rw.rs#L252)
- Pin `get_info().protocol_version` and `supported_protocol_versions()` to 2025-11-25. Guard `list_tools` and `call_tool` with the typed admission result and current connection state. Keep other routes incapable of effect dispatch. Allow-list tool names and validate arguments before forwarding. Treat init metadata and connection identifiers as untrusted protocol data. Connect only through the Writ host RPC path, verify the configured service uid by peer credentials before any send and preserve broker authorization. [Typed handler contract](https://github.com/modelcontextprotocol/rust-sdk/blob/5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc/crates/rmcp/src/handler/server.rs#L583) · [Writ local RPC contract](../M5-INTERFACES.md#j-2-local-rpc-over-unix-sockets-review-m-6-l-1-l-4-l-5)
- Bind cancellation to the SDK request context and connection lifecycle. Cancel or refuse work still pending before RPC submission. For an already submitted request, keep the broker receipt or uncertain outcome semantics and avoid automatic replay. Reject duplicate in-flight MCP request IDs and preserve the single in-flight rule of each Writ RPC connection.
- Test both `tools/list` and `tools/call` over real SDK stdio with a dispatch counter and deterministic scheduling barriers. Cover the pinned handshake, SDK fallback to the pinned revision for other initialize proposals, unsupported inline revisions, stateless and pre-ready calls, a tool received before initialization completes whose handler is delayed until after the initialized notification, back-to-back notification and tool messages, duplicate lifecycle messages and in-flight IDs, cancelled and disconnected pending calls, and a fresh connection after closure. Assert zero broker forwards for all refused calls and for `tools/list`. Assert one forward for each accepted effect-bearing `tools/call`.

## D-049 final adoption review

D-049 approves the built Chrono maintenance advisory for development only through 2026-12-17 UTC. D-048 separately covers the original unbuilt lock entry. The integrated Linux shim uses exact rmcp 3.9.0 with defaults off and features `server,transport-async-rw`. This is a reduction from the original `server,transport-io` probe. Tokio opens the nonblocking pipes and rmcp's typed async reader and writer own framing. Dropping the unused `transport-io` feature keeps `tokio/io-std` disabled in the combined build, preserving the approval subsystem's existing rule. No SDK source is patched. Enabled rmcp features are `schemars,server,transport-async-rw,uuid`.

- Reviewed all 85 registry packages in the shim's standalone all-target closure, excluding paths to the previously gated Writ crates. Every archive SHA-256 matched the lock. The [exact package approvals](../../../m5/mcp-shim/deps-allowlist.json) contain the versions, checksums, package-specific licence decisions and fingerprints. The [effective feature inventory](../../../m5/mcp-shim/dependency-features.txt) records standalone and combined feature sets including the Writ path dependencies.
- The dependency gate fingerprints the lock and the exact Cargo depth trees with names, versions, resolved features and edges. It covers Linux and all-target standalone plus all-target normal/build and all-features test workspace builds. It refuses changed fingerprints, incomplete graphs, out-of-scope Chrono or rmcp edges and the expired exception. In the ordinary scan, RUSTSEC-2026-0543 stays visible. New advisories fail, and the built candidate always fails the release check. D-048 is applied only when the Chrono package is unbuilt.
- The release-age exception under D-032 applies here because 3.9.0 is the first release with the RUSTSEC-2026-0462 fix. The shim excludes the affected client transport. D-047 limits the Apache-2.0 package licence approval to rmcp 3.9.0. [Notices](../../../THIRD-PARTY-NOTICES.md)
- The development executable has no live host RPC backend. The recording peer tests validate the actual handler and J-2 frame dispatch path. The service's existing refusal of `effect.request` remains in place until verified M5a foundations support governed activation. The shim supplies no approval or expiry clock. [Development shim](../../../m5/mcp-shim/README.md)

## Integrated service edge review

The owner-reviewed lock resides at
`a1892464c360ed02d55592bb0044a34d07f772b7` with SHA-256
`07296b5fd16902d71ca82cc1772d0aa48d0bd36fc043232ddae59a6bffafd3e7`.
The proposed integrated lock at
`bdd765c03fe7f38a9899806b3b82a65beb674d31` has SHA-256
`f0a2625ae7b6feb70fc39b8064a836b231af88cc8666edac60ca1df3e79834ab`.
The source diff adds only the `writ-service → writ-containment` edge. Registry
package versions and checksums are identical.

Run [46296651794](https://github.com/infinri/Writ/actions/runs/46296651794/job/141452049023)
emitted these exact pinned Cargo graph fingerprints. All four match the stored
D-049 review.

| Graph | SHA-256 |
| --- | --- |
| Standalone all targets | `e1781300ff4d7a1939d5a6a3da1b1ddde929831cd0b5362afd92c7500b327d6b` |
| Standalone Linux | `233aae7d2964214f5679ec97311d68b7355046af78308a6fb3bd0cfcdae700db` |
| Combined normal/build | `0824924afb8ef9d525cc767cbbfdf09361fc4a503c571858f1561b8777a883e4` |
| Combined all-features tests | `4ba932920c9877066e98cf7e6eb4b37972aa968af11057b962ee2472cc23f22c` |

**Owner decision requested.** Approve or reject replacing only the D-049
`review_sha256.lock` with the integrated hash above. Approval is scoped to
that exact lock and those four fingerprints. The existing checker still refuses
the changed lock. Its expiry at the start of 2026-12-18 UTC, development shim
scope, advisory visibility and release refusal continue to apply. Keep the
M6 Dalek advisory disposition independent.

The local sandbox recovered the pinned toolchain and base archive store.
Full offline reconstruction needs the reviewed integration supplement.
Retrieve the source-bound `writ-d049-review` and root dependency/SBOM artifacts
from the run, or replay using the transferred archives and the
[authenticated handoff procedure](../../../m5/containment-ci/development/RUST-VALIDATION.md#integration-dependency-supplement).

The owner subsequently approved the exact lock-only replacement after
independent verification against the 282-entry reviewed lock and the four
matching graph fingerprints from the hosted run at `91173a6`.
[Attributable D-049 disposition](../DECISION-LOG.md#d-049-lock-fingerprint-disposition-owner-2026-11-29)
