# M10 PostgreSQL deployment and driver candidates

This is a package-index and compatibility review for the disposable benchmark.
D-051 bounds the work to isolated fixtures and conventional tests.
Production selection needs the reviewed M10 storage contract, verified M3
effect reconciliation, and applicable M9 recovery and operations evidence.

## Server packages

The sandbox APT cache returned these Debian 13 trixie amd64 records. The sizes
describe the named packages. The installed values are package metadata in
KiB. The closure, running memory and storage growth need measurement.

| Index | Package | Exact version | Download bytes | Installed KiB | Package SHA-256 |
| --- | --- | --- | ---: | ---: | --- |
| Docker Hardened Images trixie/main | `postgresql-17` | `17.12-3+dhi` | 14,472,092 | 42,045 | `60e6c23a738b19cfb75d63a84d2ec5c445296bc4b0666776f018c7561e2b90dd` |
| Docker Hardened Images trixie/main | `postgresql-client-17` | `17.12-3+dhi` | 685,788 | 3,732 | `ab5a1d6c27151bff19e2c4eb0b026f1e696c6e438c3bdc963e5481189c20ffcd` |
| Docker Hardened Images trixie/main | `libpq5` | `18.7-3+dhi` | 133,416 | 402 | `01000946b8382879801532f04ababb8753362ce7872a3b024bb4817d6fca076f` |
| Debian trixie/main | `postgresql-17` | `17.12-0+deb13u1` | 16,760,112 | 58,680 | `72443dcedfa0bdfa79dafdf414c18498b89929eeee1555e987c87154f3082fea` |
| Debian trixie/main | `postgresql-client-17` | `17.12-0+deb13u1` | 2,066,524 | 10,721 | `53466b127f3f6e95c7a30352db7fcdd7b83d2143a03efbdcd005032b5047aa83` |
| Debian trixie/main | `libpq5` | `17.12-0+deb13u1` | 235,572 | 1,099 | `b93ae6e06672919c28eb018e7e13af34f1a94fc357f21e28488d339faf53ec98` |

Both server entries depend on LLVM 19, ICU 76, libpq, OpenSSL, GSSAPI, LDAP,
PAM, compression libraries and the corresponding client package. Debian
also requires `postgresql-common`, locales and `ssl-cert`. The DHI package
declares glibc ≥ 2.41 and OpenSSL ≥ 3.5.9. Debian declares glibc ≥ 2.38 and
OpenSSL ≥ 3.4.0. APT's top `libpq5` candidate on this host comes from
PostgreSQL 18 source. Record explicit server, client, libpq and transitive
pins for a reviewed operating profile. The major series in the package
name alone does not identify the runtime closure.

The initial comparison should use a consistent repository closure for each
candidate, with the same synthetic workloads, PostgreSQL durability
settings, locale and filesystem. Debian's existing cluster-management
packaging is a candidate for conventional provisioning. DHI has smaller
listed artifacts and needs its actual cluster bootstrap, upgrades, backup
and restore workflow tested. The disposable local Unix-socket profile
should use dedicated ordinary writer and observer roles, test peer identity
and socket permissions, and measure lock/statement timeouts. A separately
reviewed networked profile needs destination identity verification, a
pinned trust source and credential handling. No PostgreSQL server, psql or
initdb was installed or run for this review. [Debian index](https://deb.debian.org/debian/dists/trixie/main/binary-amd64/) · [Docker Hardened Images repository](https://dhi.io/deb/debian/main/) · [PostgreSQL version policy](https://www.postgresql.org/support/versioning/)

## Sandbox package resolution

On 2026-12-03, a read-only APT resolution with `--no-install-recommends`
and the three explicit Debian versions listed above selected 16 new
packages and one upgrade. Several transitive inputs selected DHI builds,
including `postgresql-common` `278+deb13u1+dhi0` and ICU 76
`76.1-4+deb13u0+dhi2`. The DHI triplet selected five new packages and
the same one upgrade (`libminizip1t64`). Already installed dependencies
are outside both counts. These counts describe changes on the existing
sandbox image. A clean Debian profile needs its own repository and base
image pins. Neither simulation installed packages or started a server.

## Rust driver candidates


Both Debian source-package records below are trixie/main amd64. These are
discovered development packages. Cargo crate archives, selected features
and production distribution provenance must receive independent review.

| Driver API | Source package | Debian package and version | Download bytes | Installed KiB | Package SHA-256 |
| --- | --- | --- | ---: | ---: | --- |
| Blocking `postgres` | `rust-postgres` | `librust-postgres-dev=0.19.9-1` | 31,264 | 158 | `47d53d44a6273e7b2f526ffd283193db9d79316e1e127b60e9b795c49c6fa0d3` |
| Async `tokio-postgres` | `rust-tokio-postgres` | `librust-tokio-postgres-dev=0.7.12-1` | 71,976 | 442 | `3bbb15cc7f020858eee77079811fdd03607e99bc22fda74c8831e93cdbdc4e19` |

The current workspace lock includes Tokio 1.54.1. The blocking driver uses
Tokio and `tokio-postgres` internally. The async driver package declares
Tokio networking, time and I/O utilities, `postgres-protocol`,
`postgres-types`, futures and `socket2`. A blocking driver merits the
first compatibility check for the synchronous broker store traits. Include
the direct async driver in the comparison where connection management
and request scheduling can use an explicitly reviewed runtime boundary.
Review blocking placement, cancellation, timeout semantics, connection
reuse and ambiguous commits for both. A native libpq-based alternative
would also need an ABI and runtime trust review. The candidate packages
were discovered through the local APT index. They were not built or
benchmarked, and package sizes exclude the dependency closure.
[Blocking crate API](https://docs.rs/postgres/0.19.9/postgres/) · [Async crate API](https://docs.rs/tokio-postgres/0.7.12/tokio_postgres/)

Collect exact selected dependency versions and advisories, fresh package
signing and archive verification, a reviewed Cargo feature and lock diff,
and connection and transaction tests before an owner decision. Record peak
client and server RSS, setup cost, latency, throughput, lock contention,
retries and recovery from the authorized disposable PostgreSQL runs.
Fixture performance establishes a reproducible workload baseline only.
