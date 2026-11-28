#!/bin/bash
# Install the authenticated repository pin entirely beneath a private sandbox prefix.
set -euo pipefail
test "$#" -eq 4 || {
  echo "usage: $0 SIGNED_DISTRIBUTION_DIR TRUSTED_OPENPGP_KEYRING SIGNER_FINGERPRINT NEW_PREFIX" >&2
  exit 2
}
dist=$(realpath -e "$1")
keyring=$(realpath -e "$2")
fingerprint=${3^^}
prefix=$(realpath -m "$4")
[[ $fingerprint =~ ^[0-9A-F]{40}$ ]]
test "$fingerprint" = 108F66205EAEB0AAA8DD5E1C85AB96E6FA1BE5FE
case "$prefix" in /home/agent/workspace/*|/tmp/*) ;; *) exit 2 ;; esac
test "$(uname -m)" = x86_64
test ! -e "$prefix" && test ! -L "$prefix"
manifest="$dist/channel-rust-1.99.1.toml"
archive=rust-1.99.1-x86_64-unknown-linux-gnu.tar.xz
verify_signature() {
  local status
  status=$(gpgv --status-fd 1 --keyring "$keyring" "$1.asc" "$1")
  awk -v f="$fingerprint" '$1 == "[GNUPG:]" && $2 == "VALIDSIG" && ($3 == f || $NF == f) { ok=1 } END { exit !ok }' <<<"$status"
}
umask 077
work=$(mktemp -d /tmp/m5a12-rust-install.XXXXXX)
trap 'rm -r -- "$work"' EXIT
if [[ -f "$dist/$archive" ]]; then
  # The verified repository base pins this distribution and signer in m1/tools/install-toolchains.sh.
  (cd "$dist" && printf '%s  %s\n' 231fcae47ee950621374725b5fc3b5441d2fbda2955ac45dd7dc816d8876cfe7 "$archive" | sha256sum --check --strict)
  verify_signature "$dist/$archive"
  printf '%s\n' "$archive" > "$work/archives"
else
  verify_signature "$manifest"
  python3 - "$manifest" "$dist" > "$work/archives" <<'PY'
import hashlib, pathlib, re, sys, tomllib, urllib.parse
manifest, root = map(pathlib.Path, sys.argv[1:])
data = tomllib.loads(manifest.read_text())
target = "x86_64-unknown-linux-gnu"
if not data["pkg"]["rust"]["version"].startswith("1.99.1 "):
    raise SystemExit("signed manifest does not describe Rust 1.99.1")
for name in ("rustc", "rust-std", "cargo", "clippy-preview", "rustfmt-preview"):
    package = data["pkg"][name]
    entry = package["target"][target]
    url = urllib.parse.urlsplit(entry["xz_url"])
    if (entry["available"] is not True or url.scheme != "https" or url.netloc != "static.rust-lang.org"
            or not url.path.startswith("/dist/") or url.query or url.fragment):
        raise SystemExit(f"unexpected distribution origin: {name}")
    archive = pathlib.PurePosixPath(url.path).name
    if not re.fullmatch(r"[a-z0-9_.-]+\.tar\.xz", archive):
        raise SystemExit(f"unexpected archive name: {name}")
    with (root / archive).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != entry["xz_hash"]:
        raise SystemExit(f"archive digest mismatch: {archive}")
    print(archive)
PY
fi
mkdir "$prefix"
while IFS= read -r component_archive; do
  extract=$(mktemp -d "$work/component.XXXXXX")
  python3 -c 'import lzma, shutil, sys
with lzma.open(sys.argv[1], "rb") as source:
    shutil.copyfileobj(source, sys.stdout.buffer)' "$dist/$component_archive" |
    tar --extract --file - --directory "$extract" --strip-components=1 --no-same-owner
  options=()
  if [[ "$component_archive" == "$archive" ]]; then
    options+=(--components=rustc,cargo,rust-std-x86_64-unknown-linux-gnu,clippy-preview,rustfmt-preview)
  fi
  sh "$extract/install.sh" --prefix="$prefix" --disable-ldconfig "${options[@]}"
done < "$work/archives"
"$prefix/bin/rustc" --version | grep -E '^rustc 1\.99\.1 '
"$prefix/bin/cargo" --version | grep -E '^cargo 1\.99\.1 '
"$prefix/bin/cargo-clippy" --version
"$prefix/bin/rustfmt" --version
printf 'Use: export PATH=%q/bin:"$PATH"\n' "$prefix"
