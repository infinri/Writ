# Install Writ Core from source

This Linux x86-64 quickstart builds the experimental service and management client from their Cargo lockfiles. It installs debug binaries in a new, user-owned directory. The optional workshop adds a package CLI, a catalog example and disposable signing tools. Use a checkout of the [Writ main branch](https://github.com/infinri/Writ/tree/main). Run the commands in Bash from its root.

## Prepare the build tools

Use a Linux x86-64 GNU environment with a C compiler and linker, binutils, pkg-config, GNU coreutils and Python 3. For a fresh setup, the scripts below also use curl, GnuPG, tar, xz and gzip. They install Rust 1.99.1, Go for the historical prototype and the pinned static SQLite 3.54.1 library under `~/.local/writ-m1-toolchains`. Set `WRIT_M1_TOOLCHAINS` before running them to choose another location.

```bash
bash m1/tools/install-toolchains.sh
bash m1/tools/install-sqlite.sh
```

If the repository toolchains are already installed, skip those two commands. Load their paths in this shell. If you provisioned Rust and static SQLite separately, skip the following command too and keep your configured Cargo and SQLite paths.

```bash
. m1/tools/env.sh
```

Check for Rust 1.99.1 and SQLite 3.54.1. The example creates a temporary directory for the installation and workshop state.

```bash
rustc --version
pkg-config --modversion sqlite3
work=$(mktemp -d)
```

## Install Core

Choose one installation below. Both use `$work/core` as the prefix. The installer requires a path that does not already exist.

**Core only** installs `bin/writ-serviced` and `bin/writ-manage-local`.

```bash
scripts/install-v2-core.sh "$work/core"
```

**Core with the workshop** uses a Python interpreter with `jsonschema==4.23.0` to validate the artifact contract at registration and execution. Create it with venv and pip below. If you already have one, export its absolute path as `WRIT_CONTRACT_PYTHON` and skip this block.

```bash
python3 -m venv "$work/validator"
"$work/validator/bin/python" -m pip install -r requirements-v2-docs.txt
export WRIT_CONTRACT_PYTHON="$work/validator/bin/python"
```

```bash
scripts/install-v2-core.sh "$work/core" --workshop
"$work/core/bin/writ-pack-workshop" --help
```

The workshop help lists `register`, `run` and `result`. Check the two Core executables after either installation.

```bash
test -x "$work/core/bin/writ-serviced" && test -x "$work/core/bin/writ-manage-local"
```

Continue in this shell to author and run a package with the installed workshop. [Package tutorial](../../m11/README.md)

The installer starts no services. Operators provision sockets, credentials and trust separately. Signed native delivery and rollback have their own procedures. Stable release qualification remains open. [Installed management client](../../m9/management/README.md) · [Native delivery](../../m12/migration-fixtures/README.md) · [Release criteria](../implementation/V2-PUBLIC-DEVELOPMENT.md)
