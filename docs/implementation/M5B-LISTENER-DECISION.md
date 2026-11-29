# Host listener identity for M5b

Status is proposed for owner disposition after the pinned deployment observation.

J-2 requires a concrete non-root service UID from trusted installation
configuration. A hook, CLI or shim must verify that UID through
`SO_PEERCRED` before it sends a request. J-8 selects a systemd-held
listener across restarts and the prepared unit uses `Accept=no`.
`SocketUser=writ` changes socket inode ownership. The socket inode and
the peer credentials are separate kernel observations.

A disposable local Unix-socket check from the previous integration cycle
recorded listener UID 0, inode UID 65533, and connected client peer UID 0.
That check exercised ordinary Unix socket behavior. The pinned systemd
deployment still requires an independent owner observation of the listener
identity before and after acceptance and across a normal service restart.
Report the kernel, systemd and unit identities, the socket inode ownership
and mode, and the connected peer UID. Use a read-only credential observation
with no operation payload.

If the pinned observation reproduces this mismatch, the owner must decide
who holds the listener across restarts and how clients authenticate it.
The preferred direction for review is a dedicated socket owner running with
the approved non-root UID that creates the listener and retains it across
worker restarts. The design must account for supervisor and worker identity,
filesystem publication in the approved path, descriptor transfer and
validation, shutdown refusal, and socket continuity. It must preserve
server-side client UID admission and the current scope and key boundaries.
Choosing it requires an explicit J-8 deployment decision and review of
which process may create, retain and pass the listening descriptor.

A different decision could keep the current system instance as listener
owner and adopt a new authenticated service-identity mechanism. That
changes J-2 and requires a reviewed binding to the service behind the
listener before any operation bytes are disclosed. Socket ownership by
itself leaves the mechanism incomplete.

The reusable service client readback accepts a connected Unix socket and
the trusted configured service UID. It authenticates the peer, sends only
the original idempotency key, and decodes the closed receipt-status states
under one deadline. Asset and endpoint selection remain installation
responsibilities. Unavailable or absent status supplies no retry authority.

[Interfaces](M5-INTERFACES.md) ·
[Prepared socket unit](../../m5/reference-vm/service/writ-host.socket)
