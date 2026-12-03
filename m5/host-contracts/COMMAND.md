# Host command entry point

`command_main.rs` runs the existing create-only client and scoped receipt
readback. Each invocation opens at most one fresh Unix connection. The
connection deadline is two seconds and the exchange deadline is ten seconds.
The client checks the configured non-root service UID before sending any
application bytes. Missing build bindings disable the command. Runtime
arguments, environment variables and the working directory do not select the
endpoint or UID.

The reviewed installation supplies the socket path and exact service UID at
build time. Use those settings only after J-2 and J-8 resolve the installed
listener identity. The entry point and synthetic process tests can be built
before that disposition.

## Build and verify

Build the locked workspace crates and `libwrit_host_adapter.rlib` using the
existing [host adapter build commands](README.md#advisory-hook-executable).
Also build `writ-service` in the same Cargo target directory. With
`host_check` set to that directory and `SQLITE3_LIB_DIR` set to the reviewed
native library directory, run:

```bash
rustfmt --edition 2021 --check m5/host-contracts/command_main.rs
python3 -B m5/host-contracts/test_command_main.py "$host_check"
```

The test builds three variants under a private directory as a non-root
user. It exercises a recording peer, a mismatched UID, a missing binding,
a full socket queue, a lost reply, explicit readback after a listener
restart and a lost stdout acknowledgment. The restart test also verifies that
runtime environment variables and the working directory cannot select a
separate listening socket.
The unbound build refuses to connect. A reviewed bound release uses these
compiler inputs:

```bash
WRIT_HOST_SOCKET="$reviewed_socket" WRIT_HOST_SERVICE_UID="$reviewed_service_uid" \
  rustc --edition=2021 -D warnings m5/host-contracts/command_main.rs \
  -L "dependency=$host_check/debug/deps" -L "native=$SQLITE3_LIB_DIR" \
  --extern "writ_host_adapter=$host_check/libwrit_host_adapter.rlib" \
  --extern "writ_kernel=$host_check/debug/libwrit_kernel.rlib" \
  --extern "writ_service=$host_check/debug/libwrit_service.rlib" \
  -o "$host_check/writ-host"
```

The command prints one `writ-host-command-result/1` JSON record on stdout.
A receipt confirms the exchange. Use its status to learn the effect
outcome. On exit 3, preserve the original idempotency key and use the
explicit readback command. Absence of a receipt or loss of stdout never
triggers an automatic resubmission.

```bash
writ-host receipt-status --idempotency-key "$original_key"
```
