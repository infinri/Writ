# Model adapter contract fixtures (M5b-05)

This standalone Rust workspace contains the shared model contract, the agent-side runner, a local text stub and a hosted structured-tool stub. The four crates use only local dependencies. The production workspace does not depend on them. The external-host path takes no model binding. The managed path uses a locally configured tenant and project policy. Before any adapter receives a prompt, the runner checks the configured provider ID, residency, capability and exact egress endpoint. It repeats the same checks at each fallback and refuses incomplete scope, missing or ambiguous policy bindings and duplicate provider IDs. A hosted binding requires an approved endpoint. The model request carries only task, prompt and capability.

Synthetic coding, research and review tasks produce text or tool proposals. Providers can return owned generated data. The deterministic stubs use fixed values. Proposals carry no authorization decisions, grants, permits or receipts. The tests cover incompatible output and providers that lack eligibility, including forbidden endpoint and region. The boundary test calls the actual kernel with existing golden fixtures while the model is unavailable and after it offers a tool proposal. Allow, deny, approval-required and unavailable decisions remain identical. The test uses no model SDK or network. [M5 start plan](../../docs/implementation/M5-START-PLAN.md)

Run the fixtures from the Writ root with the pinned Rust toolchain.

```bash
source m1/tools/env.sh
test_dir=$(mktemp -d)
manifest=m5/model-contracts/Cargo.toml
model_debug="$test_dir/model/debug"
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

Production adoption still requires trusted provider configuration, transport enforcement of the actual destination including redirects, and verification of the kernel, broker and service dependency closures.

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
I/O. The stream treats provider usage as a reported count. Adapters must map only documented successful completion to the normalized event, omit or null the finish reason, or supply the exact normalized reason `success`. Raw provider terminal reasons are refused. The metered entry point reserves separate input and output allowances before opening a transport. All attempts for one request share that budget, including fallback. The transport receives the reserved limits and the same request ID, provider ID and attempt sequence supplied to the independent meter. The meter returns its recorded identity with the final counts. Missing or mismatched measurements consume the full reservation. An independently measured failed attempt still consumes its measured usage, and exceeding either reserved limit closes the request budget. The stream releases successful proposals only after final measured counts agree with the provider report. The trusted caller supplies a unique request ID, the selected provider binding and a meter using the configured counting units. Provider-specific translation, a trusted independent meter, transport cancellation, provider-side limit enforcement, endpoint and redirect enforcement, and production routing remain pending. The offline consumer refuses structured-output objects and numeric cost metadata until their consumer and accounting contracts are defined.

The managed streaming entry point uses the same eligibility function as
the proposal runner. It passes each selected binding's exact configured
destination to the transport and preserves the request-wide budget across
primary and fallback attempts. Cancellation, an exceeded reservation or
insufficient remaining allowance stops fallback. The tests exercise this
composition through the normalized stream boundary. A production adapter
must enforce the destination and redirect policy at the I/O boundary.
