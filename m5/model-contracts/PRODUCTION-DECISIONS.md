# Managed model and HTTPS deployment decision evidence

## Production model and tokenizer

D-045 M5-D11 and ADR-0006 require an optional ModelAdapter with no
provider SDK in the kernel or broker, external-host operation without a
model API, and broker authorization for every proposed tool effect. The
model runtime contract also requires scoped egress and residency, bounded
cancellation and streaming, explicit capability negotiation, and a shared
budget across eligible fallback attempts. The existing HTTPS configuration
supports `hosted_eu` only and binds an installation-owned hostname, socket
address and exact model ID. The repository records no approved production
provider, model snapshot or tokenizer. [D-045](../../docs/implementation/DECISION-LOG.md)
 · [ADR-0006](../../docs/decisions/ADR-0006-model-and-domain-independence.md)
 · [Model runtime contract](../../docs/architecture/model-agnostic-runtime.md)

The implemented protocol is `POST /v1/chat/completions`, one `user` message,
one streamed completion, `max_completion_tokens`, and final usage via
`stream_options.include_usage`. The structured-tool form adds the three
locally registered function schemas and `tool_choice: required`. The decoder
requires the exact model ID in the responses. The configured model must be
a provider-confirmed immutable revision whose returned model ID satisfies
that binding. Alias validity, API version, deprecation horizon and residency
are review inputs for the selected account and endpoint. The Rust serializer
defines these wire bytes. The provider must supply or attest to the internal
framing that adds roles, wrappers and tool overhead before tokenization.
[Request and response implementation](runtime/openai.rs)

| Candidate | Compatibility and maintenance | Resource and dependency evidence |
| --- | --- | --- |
| Provider-maintained local tokenizer and revision-specific framing | Preferred investigation when the provider publishes both artifacts. Pin implementation, vocabulary and template digests with the model revision. Review licensing, update cadence and upstream reference compatibility. | Measure vocabulary and initialization memory, cold and warm latency, maximum input and tool-schema overhead after obtaining the artifacts. |
| An OpenAI-family model with `tiktoken` or a Rust implementation such as `tiktoken-rs` | Text encoding and model mapping are candidate components. A Chat Completions integration also needs authoritative framing and reference counts for the actual endpoint, including the structured-tool form. Review the tokenizer data source and native or Rust dependency closure separately. | Versions, resolved dependency closure, resource consumption and correctness depend on the selected model artifacts. No candidate was installed or benchmarked in this review. |
| Provider with an exported tokenizer and template using Hugging Face `tokenizers` | An exact exported template can be paired with the vocabulary if the serving profile uses the same artifacts. An OpenAI-compatible wire API alone establishes no framing parity. | Include the template engine, vocabulary and tokenizer libraries in the dependency and resource review. The current installation schema has no local HTTPS provider residency mode. |
| Provider-side token count service | Useful for authorized reference collection if it counts this exact API request and immutable revision. The local preflight runs before dispatch and any remote count would be an additional governed disclosure. A different API's count or a completion stream's own usage cannot establish this contract by itself. | Additional network hop, authorization and privacy review. No reference lookup or paid inference was run. |

Before model selection, obtain a provider-documented account and endpoint
contract for regional processing and retention, an immutable revision with
the required capability set, authoritative framing or a verified upper-bound
method, and reference counts for text, Unicode, escaping, tool schemas,
context boundaries and all installed capabilities. `Provider::validate_input_references`
exercises the exact runtime body and requires coverage for each configured
capability. Use these vectors to verify equality for the reference set. The
review must separately establish a safe upper bound for supported production
inputs. The final provider usage fields are a provider report. The independent
producer still needs an authenticated final-charge source with an exact
attempt correlation contract for success, timeout, cancellation and restart,
including cases where the client never receives a successful response. The
existing store can retain an authenticated final reading after verification.
Public OpenAI documentation and public tokenizer registry queries returned
local-policy HTTP 403 during this review. No vendor capability or revision is
qualified by those results.

## Durable meter namespace

A socket address and peer UID authenticate the configured local connection.
They can be reused across deployments, and a valid charge for a reused
request ID could belong to a different meter database. Version 2 runtime
settings therefore carry an installation-assigned namespace for the durable
meter ledger. The requesting store commits it with the request claim before
any reservation. A replacement ledger needs a fresh namespace, and a move
of the original ledger can reuse its namespace with a newly configured peer.

A per-request binding supports configuration changes across requests. An
additive SQLite table keeps the old reservation data and preserves its
exact-attempt identities. Startup never stamps a new namespace on legacy
pending requests. Their reservations stay charged until a separately
verified exact reading is available. Both runtime transports match the
configured namespace against the live request journal before dispatch.
Restart reconciliation checks the persisted binding before opening a meter
connection. Version 1 settings preserve the legacy live-call contract.

The namespace comes from trusted installation settings and persists in
the independently provisioned local meter database. The version 2 lookup
and producer protocols bind the same namespace on both peers, including
an explicit result for a missing exact charge. The independent usage producer still needs the selected provider's authenticated usage
contract and exact upstream attempt correlation. [Requesting store and recovery](README.md#durable-requesting-side-reservations)

## Curl deployment profile

Requirements are an installation-owned absolute executable and filesystem
trust source, reproducible provenance, HTTPS with a TLS 1.2 minimum,
hostname verification over the selected address, disabled proxy and curl
startup configuration, refusal of redirects, and bounded generation across
all eligible routes. The package helper records and verifies exact executable
and optional CA bytes before publishing the staging directory. Review all
runtime libraries, their updates and certificate-store behavior on the actual
target base image. In particular, determine whether the selected curl/TLS
backend combines an explicit CA file with a platform CA directory.
[HTTPS implementation](runtime/hosted.rs) · [Staging helper](package-curl.sh)

| Candidate (amd64) | Provenance and compatibility | Measured footprint or outstanding evidence |
| --- | --- | --- |
| Docker Hardened Images Debian 13 curl and libcurl4t64 `8.14.1-2+deb13u7+dhi1` | Installed sandbox packages from `dhi.io/deb/debian/main`. APT index SHA-256 for curl is `3cf33c258c69b5739ead1f02d98287245cdd8e69ae51ad4c57bb5d19c602853d` and for libcurl is `211686fe4c2c0b2472f415b04027a0efbb11b86cd5924ad4ce693e08ccd2ffbf`. libcurl requires glibc >= 2.41 and libssl3t64 >= 3.5.9. The installed libssl3t64 is `3.5.9-1~deb13u1+dhi2`. | Executable 321,880 bytes, libcurl ELF 1,004,200 bytes and current effective CA file 223,522 bytes. Thirty new `curl --version` processes showed 9.375 ms p50, 10.814 ms p95, 12,760 KiB maximum RSS by `wait4` in this sandbox. These are process startup samples with warm filesystem caches. |
| Debian trixie curl and libcurl4t64 `8.14.1-2+deb13u7` | APT metadata from `deb.debian.org/debian`. SHA-256 for curl is `135636bd8b713c582d33e50ec4e36ea55cc3c5da3f12bbeb6b87d2bcbd3a0649` and for libcurl is `4f89bd3e7a33bbd8f7422817a8a8e2233c9e194fda9c331e33bf98705f525bfc`. Combined packages require glibc >= 2.38 and libssl3t64 >= 3.3.0. | APT archives are 270,212 and 391,640 bytes respectively. Target execution, latency and resource consumption are outstanding. |
| Minimal custom curl build | Candidate for inventory reduction if required by the production closure. It adds the build recipe, TLS library pin, tooling, patch cadence, reproducibility proof and distribution responsibility. | No custom build or performance numbers are available. Its exact version must be selected with the deployment base. |

The observed DHI curl binary hashes to
`62b2bf9bd392dcd67e1e65299eca51ccf1291712231ead1b3ec7e852a7bca3e9`.
In addition to the loader, libc, libz and libcurl, the runtime resolves
OpenSSL, GnuTLS, HTTP/2 and HTTP/3 libraries, Brotli, zstd, IDN2, PSL, LDAP,
Kerberos, RTMP, SSH2 and their transitive libraries. The sandbox has
`ca-certificates` `20250419+deb13u1+dhi0`. Its locally assembled bundle hashes
to `f1b3a4da2db61f6291de08f366cfbe792829e66b399fb041fcd84581671d66cd`.
These observed hashes describe sandbox inputs. Production provenance needs
package verification against signed repositories plus an inventory of all
target-linked library versions and the effective trust store, including local
trust additions and rotation handling.

On the sandbox DHI build above, a curl diagnostic with an empty environment
reported the explicit fixture `--cacert` as `CAfile` and `/etc/ssl/certs` as
`CApath` during a successful loopback TLS handshake. Review the effective
platform directory as part of the trust source for this configuration.

After three warmups, 30 new curl processes each opened a new loopback TLS
connection to a Python HTTPS fixture. Curl restricted the transfer to HTTPS,
used HTTP/1.1 and a TLS 1.2 minimum, pinned the fixture hostname to its loopback
address and verified its certificate against the explicit fixture CA file.
The fixture returned an empty HTTP 200 response to each GET. Process launch
to successful exit took 7.652 ms p50 and 12.885 ms nearest-rank p95. Maximum
observed curl RSS was 25,344 KiB via `wait4`. These timings include process
startup and the local fixture round trip. Target-image execution, inference
latency and a production trust-rotation rehearsal remain outstanding.

Evaluate the supported base image's curated distro package first. Both
candidate packages avoid maintaining a separate curl build. Completing the
decision requires the designated target release and architecture, package and
trust-source provenance, an advisory review, effective trust and failure
tests, measured end-to-end HTTPS overhead and an update-and-rollback plan.
No production curl profile is selected by this review.

### Explicit CA trust

Version 2 hosted settings select a checksum-verified CA bundle and the
packaged empty certificate directory. This uses the documented OpenSSL curl
`--capath` override and keeps the compiled-in CA directory out of bundle-only
deployments. The alternative of setting `--cacert` alone leaves the compiled
CA directory in use on the measured DHI build. An empty argument for
`--capath` is refused by that curl version. The named empty directory
requires no new runtime dependency and is packaged alongside the bundle.
Version 1 settings retain their original behavior.

A fresh loopback comparison on DHI curl used the same fixture CA, pinned
loopback address, TLS 1.2 minimum and HTTP/1.1 for both settings. After three
warmups per mode, 30 fresh curl processes per mode alternated order. With
the compiled CA directory, process-to-exit latency was 20.012 ms p50 and
26.460 ms nearest-rank p95. With the empty explicit directory, it was
19.117 ms p50 and 23.414 ms p95. Both observed maximum RSS values were
29,476 KiB via `wait4`. These include process startup and a Python loopback
TLS round trip. The measurements are for this sandbox and do not establish
performance or TLS-backend compatibility on the target guest.

The Ubuntu 24.04 LTS amd64 reference environment calls for evaluation of
its own maintained curl package. Acquisition of its current signed security
index at `security.ubuntu.com` returned a local-policy HTTP 403 in this
cycle. The exact target package, ABI closure and target trust rotation
remain open. [curl option reference](https://curl.se/docs/manpage.html#--capath)

### Load-time runtime profile

For glibc amd64, GNU `readelf` recursively enumerates ELF dependency
declarations and checks the fixed interpreter. The supported profile uses
root-controlled paths and symlink chains under the distribution image,
rejects embedded search paths, audit and filter declarations, and uses
`/usr/lib/x86_64-linux-gnu` as its library directory. The profile pins
the exact executable, CA bundle, interpreter, and resolved absolute
library paths and digests. An observation is static and emits a candidate
for review. Staging and standalone readback require the independently
supplied profile SHA-256. Only after checking the complete reviewed closure
does readback call the verified interpreter with `--list`, a clean
environment, configured library directory and disabled cache and hwcaps.
It refuses a system preload. The verifier blocks the controlled loader at its first
listing write, then reads that child's Linux procfs auxiliary vector and memory
maps. It checks file device and inode identities, requires the complete mapped
file set, binds each named row to its file mapping, and identifies the kernel
vDSO by its mapping and `AT_SYSINFO_EHDR`. An unnamed row must match the
vDSO or the packaged executable's unique offset-zero mapping. Unrecognized
executable mappings fail verification. Trace output must match the verified
static closure before the packaging helper atomically publishes the directory.
This requires Python 3.11 or later, GNU binutils and the supported glibc
loader at packaging and readback time. The target image and its tools
must already be trusted, and its paths must remain stable during review.

The local DHI curl fixture resolved 33 distinct files totaling 22,678,464
bytes. The profile was 6,004 bytes. In the sandbox, 20 fresh static-plus-trace
verifier processes after three warmups measured 107.199 ms median and
119.270 ms nearest-rank p95, with maximum RSS of 22,624 KiB by `wait4`.
The timing includes process startup, ELF inspection and digest readback.
Target package versions, modules loaded after startup, and actual service
resolution on the target image remain open.


The opt-in `curl-verified` transfer path runs the installation-controlled
`/bin/sh` and `/usr/bin/python3 -IB`, Python 3.11+ standard library, GNU
`/usr/bin/readelf`, the exact reviewed glibc interpreter, curl, its load-time
libraries, the selected CA bundle and the empty certificate directory.
The verifier supplies an empty stdin to readelf and the loader trace,
and execs curl with an empty environment. Installation administrators
retain control over package files, ancestor directories, system tools and
library updates throughout verification and transfer. Python, shell,
readelf, modules loaded after startup and target package provenance require
coverage in the shipped platform inventory. The local Debian glibc rehearsal
rotates two independently staged test trust bundles, verifies that each
rejects the other peer and reopens the retained prior bundle. Target-image
package and trust qualification remains open.
