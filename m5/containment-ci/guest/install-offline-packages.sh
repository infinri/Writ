#!/bin/bash
# Run only inside the designated, freshly booted disposable build guest.
set -euo pipefail
test "$#" -eq 2 || {
  echo "usage: $0 SNAPSHOT_DIR REVIEWED_SNAPSHOT_MANIFEST_SHA256" >&2
  exit 2
}
[[ $2 =~ ^[a-f0-9]{64}$ ]]
snapshot=$(realpath -e "$1")
test "$(id -u)" -eq 0
systemd-detect-virt --vm --quiet
. /etc/os-release
test "$ID" = ubuntu && test "$VERSION_ID" = 24.04
test "$(dpkg --print-architecture)" = amd64
test ! -L /etc/writ-disposable-vm
test "$(stat -c '%u:%a' /etc/writ-disposable-vm)" = 0:644
test "$(cat /etc/writ-disposable-vm)" = "$(printf '%s\n' writ-disposable-vm/1 name=writ-m5a12-qualification)"
test "$(ls -1 /sys/class/net)" = lo
cd "$snapshot"
test "$(sha256sum < SHA256SUMS | cut -d ' ' -f1)" = "$2"
sha256sum -c --strict SHA256SUMS
for suite in noble noble-updates noble-security; do
  gpgv --keyring "$snapshot/repository/archive-keyring.gpg" "repository/$suite.InRelease"
done
# Compare package identity, version and architecture. Ignore status-file ordering.
package_status() {
  dpkg-query --admindir="$1" -W -f='${db:Status-Abbrev}\t${binary:Package}\t${Version}\t${Architecture}\n' | LC_ALL=C sort
}
work=$(mktemp -d)
install -m 0600 base-status "$work/status"
package_status "$work" > "$work/base.tsv"
package_status /var/lib/dpkg > "$work/current.tsv"
cmp "$work/base.tsv" "$work/current.tsv"
debs=()
while IFS=$'\t' read -r package version architecture filename; do
  [[ $filename != */* && $filename == *.deb && -f $snapshot/debs/$filename ]]
  test "$(dpkg-deb -f "$snapshot/debs/$filename" Package)" = "$package"
  test "$(dpkg-deb -f "$snapshot/debs/$filename" Version)" = "$version"
  test "$(dpkg-deb -f "$snapshot/debs/$filename" Architecture)" = "$architecture"
  debs+=("$snapshot/debs/$filename")
done < versions.tsv
if (("${#debs[@]}")); then
  DEBIAN_FRONTEND=noninteractive apt-get     -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=- -o "Dir::State::lists=$work"     --no-download --no-install-recommends --no-remove -y install "${debs[@]}"
fi
while IFS= read -r package; do
  test "$(dpkg-query -W -f='${Status}' "$package")" = "install ok installed"
done < requested-packages
package_status /var/lib/dpkg > /root/m5a12-installed-packages.tsv
