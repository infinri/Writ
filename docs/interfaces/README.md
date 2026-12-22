# Core CLI and API reference

| Interface | Caller and purpose |
| --- | --- |
| `writ-manage-local` | A local operator submits a scoped management operation to its configured owner. The source installer provides this executable. The native Linux archive also installs it as `bin/writ`. |
| `POST /manage/v1/<family>` | A signed-in Control Center user submits the same management JSON through the loopback HTTPS gateway. |
| `writ-serviced` and Unix RPC | The installed service handles trusted host and administrator operations on separate sockets. |

The source installer provides binaries. A deployment supplies its identity catalog, stores, sockets and issuer. For a disposable package exercise with those authorities supplied by the workshop, use the tutorial. [Source installation](../getting-started/install.md) · [Package workshop](../../m11/README.md)

## Local management CLI

`writ-manage-local FAMILY MANAGEMENT_DB CREDENTIAL_FILE` reads one JSON object (up to 40 KiB) on standard input and writes the response to standard output. Set `WRIT_MANAGEMENT_IDENTITY_DB` to the absolute path of the identity catalog in the client environment. Supply the credential directly as a regular file of at most 512 bytes, owned by the caller with no group or other access. The client rejects a final symlink. Use the database, credential and environment provisioned for the operation. [Client dispatch](../../m9/management/src/main.rs) · [Owner configuration](../../m9/management/README.md)

A management Viewer, Policy author or Publisher can read their own credential metadata in the granted scope. Set the shell variables to your installation's paths and replace the example tenant and project with that scope.

```bash
export WRIT_MANAGEMENT_IDENTITY_DB="$identity_db"
"$prefix/bin/writ-manage-local" identity "$management_db" "$credential_file" <<'JSON'
{"version":"/manage/v1","scope":{"tenant":"team","project":"docs"},"operation":"identity.credential"}
JSON
```

For this operation, success returns `ok: true` and a `result` containing the subject, fingerprint, status and expiry. A refusal exits nonzero and ordinarily returns `ok: false` with `error.code`, `error.message` and `error.pointer`. Run `writ-manage-local help` to print the offline HTML error guide. Selected reads and previews accept `--html`. [Wire responses](../../m6/management/src/wire.rs) · [Error help](../../m9/management/README.md#management-error-help)

### Management families

These names select the CLI command or HTTPS route. Each request also names an operation. For example, `curate` serves knowledge lifecycle operations, while `knowledge` serves retrieval. Operations have their own scope, permissions, input limits and required owner configuration. [Browser routes](../../m9/browser_management.py) · [Operation decoder](../../m6/management/src/wire.rs)

| Families | Purpose |
| --- | --- |
| `identity`, `administration`, `keys` | Current credential metadata, scoped administration and key custody |
| `policy`, `contracts`, `evaluators`, `waivers`, `packs` | Policy and contract lifecycle, evaluator registry, criterion waivers and package operations |
| `knowledge`, `curate`, `memory` | Evidence retrieval, source management and Recall |
| `approvals`, `audit` | Approval channel and requests, activity and access review |
| `integrations`, `operations`, `settings`, `search` | Integration configuration, health and diagnostics, settings and scoped search |

For headless verification and first-administrator enrollment, the CLI also has standalone commands such as `verify-audit` and `bootstrap-admin`. These commands have their own arguments. [Audit verification](../../m9/management/README.md#audit-exports-adapter-coverage-and-diagnostics) · [First local administrator](../../m9/management/README.md#bootstrap-the-first-local-management-administrator)

## HTTPS management API

The gateway listens on 127.0.0.1 with TLS. The login issuer supplies a current `__Host-writ-session` cookie for one tenant, project and dedicated management credential. Submit JSON to `POST /manage/v1/<family>` with `Content-Type: application/json`, the matching `Origin` and the root form's CSRF token in `X-Writ-CSRF`. The JSON body must be at most 40 KiB and its scope must equal the session scope. The gateway selects the credential and invokes the installed management client. [Browser setup](../../m9/management/README.md#installed-policy-identity-and-browser-access) · [Gateway handler](../../m9/browser_management.py)

For example, from the signed-in Control Center home page, request the same credential metadata with the tenant and project shown there. The browser supplies the same-origin cookie and origin.

```js
const response = await fetch("/manage/v1/identity", {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "X-Writ-CSRF": document.querySelector('input[name="csrf"]').value
  },
  body: JSON.stringify({
    version: "/manage/v1",
    scope: {tenant: "team", project: "docs"},
    operation: "identity.credential"
  })
});
console.log(response.status, await response.text());
```

| HTTP status | JSON route behavior |
| --- | --- |
| 200 | Management command succeeded. The default response format is JSON. For an operation with an HTML view, request it with `Accept: text/html`. |
| 400 | Management command exited unsuccessfully. Inspect the returned error code for the cause, including revision conflicts. |
| 403 | The gateway refused the request, for example on a session, origin, CSRF or scope mismatch. The body is plain text. |

Mutation inputs depend on the operation. A revision, idempotency key or preview intent, where required, belongs in the JSON body. The installed route coverage and paired CLI/HTTPS tests are profile-specific. [Scoped HTTPS tests](../../m9/test_browser_management.py) · [Control Center design](../control-center/management-api.md)

## Native service and Unix RPC

`writ-serviced --config PATH` serves requests on inherited Unix sockets under the configured service identity. Operators can use `--init` to initialize local storage, `--init-runner MANIFEST` to provision runner stores, and `--print-static-facts` to report observations for a configured deployment plan. Offline maintenance includes `--bootstrap-admin`, `--bootstrap-status` and scoped `--trial-readback` against the stopped ledger. Every mode takes `--config PATH`. Invalid arguments or config exit with status 2. [Service entry point](../../service/src/main.rs)

The RPC service binds a connection to an endpoint and configured OS peer UID before reading bytes. Each frame starts with a four-byte big-endian payload length and a one-byte type. Both sockets accept JSON control frames (0x01) up to 64 KiB. Only the host socket accepts ingest data frames (0x02), up to 1 MiB. For example, `host.sock` accepts scoped `snapshot.ingest.file`, and `admin.sock` handles `readiness`. A framing violation receives `REQUEST_REFUSED` and the connection closes. A connection above a configured connection cap closes unread. [RPC contract](../../rpc/src/lib.rs) · [Socket integration tests](../../service/tests/service_rpc.rs)
