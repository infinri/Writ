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
The unbound build refuses to connect. For release staging, build the
locked workspace dependencies and supply the installation socket and UID
to the packager. The destination parent must already exist and the output
path must be new. The packager publishes the executable atomically after both
compiler invocations succeed and fails if another process claims that path.

```bash
cargo build --release --locked --target-dir "$host_check" \
  -p writ-kernel -p writ-rpc -p writ-service
m5/host-contracts/package-command.sh "$host_check" release \
  "$reviewed_socket" "$reviewed_service_uid" "$staging_dir/writ-host"
```

The process tests use the same packager for the bound executable. To use
release build outputs, build `libwrit_host_adapter.rlib` against the release
libraries at the same target-root path and append `release` to the Python
test command.

The command prints one `writ-host-command-result/1` JSON record on stdout.
A receipt confirms the exchange. Use its status to learn the effect
outcome. On exit 3, preserve the original idempotency key and use the
explicit readback command. Absence of a receipt or loss of stdout never
triggers an automatic resubmission.

```bash
writ-host receipt-status --idempotency-key "$original_key"
```
