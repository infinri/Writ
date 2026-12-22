# Enterprise OIDC verifier candidate

This isolated candidate exercises the M10 PostgreSQL enterprise challenge
interface with OpenID Connect Core authorization-code flow and S256 PKCE.
Deployment must supply its exact HTTPS issuer, authorization and token
endpoints, client ID, redirect URI, current public signing key and its key
ID, privileged ACR, required AMR, maximum ceremony age and a signed,
provider-specific credential identifier. There are no default providers,
human identities, signing keys or MFA classifications. This candidate uses a
public PKCE client, one pinned RS256 key, a single audience and authenticated
code-exchange claims. Other client profiles require separate review.

The containing service must bind the pending callback state to its separately
authenticated browser session. The adapter compares that session and state,
exchanges the code only at the pinned endpoint with TLS verification and
without redirects, and uses Authlib's CodeIDToken signature and claims
validators. The SQL enrollment and verifier logins are separate. A valid ID
token yields evidence only for the original challenge, scoped enrollment
and displayed pending request. A human decision and its grant continue to
require the broker's use-time separation and authorization transaction.

The disposable December 8 TLS endpoint enforced an exact callback, S256
verifier and one-use code. The run covered forged signatures, issuer,
audience, authorized party, nonce, MFA method and freshness, authenticated
browser binding, expiry, future issuance and absent credential identity.
The runtime used Debian trixie's Authlib 1.6.0-1+deb13u1, cryptography
43.0.0-3+deb13u1 and CPython 3.13.5-2+deb13u5, extracted against the local
authenticated package index. The distribution advisory check reported
unresolved findings for this input. This directory is excluded from installed
profiles. A maintained advisory-clearing input, dependency review and
verification of the admitted provider and service binding are required
before shipping. The official Cargo and Python package indexes returned
local network policy denials. No exception or suppression was added.

A separate local-index review found Debian go-oidc 3.4.0-2 depended on
go-jose.v2 2.6.3-3 with four OSV findings. Debian Iddawc 1.1.9+ds-2
requires GnuTLS, whose Debian 3.8.9-3+deb13u4 candidate had nine OSV
findings. Neither selection cleared dependency enforcement. The official
Go module service also returned a local network policy denial.

The December 12 review verified the Debian archive signatures on the current
trixie security and updates indexes, checked their package-list SHA-256
digests and matched the current main InRelease to the authenticated local
index. The signed Docker Hardened Images index offered the same GnuTLS
build. No reviewed runtime acquired a clearing update. Current Debian OSV
results include 17 findings on the Authlib source package, three on
cryptography and 27 on CPython, four on go-jose.v2 and nine on each reviewed
GnuTLS build. The earlier disposable acceptance evidence still applies only
to the exercised build. Ship the provider-neutral adapter once an authenticated
clear runtime is integrated and conventionally tested against its service
binding. Actual issuer, assurance policy and service identity designation
remain deployment-specific. [Combined acquisition inputs](../../docs/implementation/REGISTRY-ACQUISITION.md)

The authenticated December 12 acquisition supplied Authlib 1.9.11,
cryptography 51.0.1 and their Python dependencies for CPython 3.13 on
x86-64 and ARM64. On the retained x86-64 interpreter the disposable PKCE
exchange and refusal tests passed with both the acquired wheels and the
previous Debian packages. The verifier sets a minimum of TLS 1.2 on its own
default client context and refuses a caller-supplied context with a weaker
minimum. Claim validation failures from the acquired joserfc backend are
handled as refusals. Installed integration still requires a cleared and
authenticated interpreter and native-library closure for both target
architectures, followed by target packaging and regressions.

The Astral 20261211 CPython 3.13.18 release attestations verified for both
GNU/Linux architectures. Both install trees include a Tk extension built with
FreeType 2.14.1. Its upstream source falls within CVE-2026-23865. Both targets
also require the GNU dynamic loader and libc. The Ubuntu 24.04 glibc advisory
UBUNTU-CVE-2026-146837 has an open affected range. The full distribution
therefore remains outside the shipped profile. Native x86-64 conventional
verification exercised CPython's OpenSSL 3.5.10 and the cryptography wheel's
OpenSSL 4.1.1. The callback now corroborates the recorded verdict, request,
display digest, principal, credential and nonce before its PostgreSQL
transaction commits. The returned digest identifies evidence for that review.
[FreeType advisory](https://www.cve.org/CVERecord?id=CVE-2026-23865) ·
[Ubuntu glibc advisory](https://api.osv.dev/v1/vulns/UBUNTU-CVE-2026-146837)

### Isolated headless install

With Python 3.14 and zstd support, use the verified Astral receiving kit and the
authenticated wheel-resolution directories to assemble a new private test tree.

```sh
python3 assemble_headless.py "$KIT" "$WHEELS" x86_64 "$RUNTIME" > manifest.json
"$RUNTIME/bin/python3.13" -IB -c 'import enterprise_oidc, ssl; print(ssl.OPENSSL_VERSION)'
```

Use `aarch64` for the ARM64 tree. Each manifest binds the installed adapter,
interpreter, selected standard library, five wheels, license files and ELF
inputs to file hashes. The assembler uses release-specific pins. External
system libraries, the database client, trust roots and the deployed session
and verifier bindings require separate target receipts. This install is for
conventional testing under the existing OIDC review profile.

The cffi 2.1.1 Linux wheel build selects libffi v3.4.6 with static linking.
Both retained wheel binaries define the recipe's renamed `cffistatic_ffi_call`
symbol. The headless assembly includes the v3.4.6 copyright and permission
notice alongside the interpreter's separate libffi notice. The build recipe
downloads a tag URL without checking a content digest. Native clearance still
requires evidence binding the wheel build to its exact source input.
[Wheel recipe](https://github.com/python-cffi/cffi/blob/fd33e7700f0ebafe6f30bd5053f13327221b77a2/.github/workflows/ci.yaml#L165-L181)
· [libffi notice](https://github.com/libffi/libffi/blob/3d0ce1e6fcf19f853894862abcbac0ae78a7be60/LICENSE)
