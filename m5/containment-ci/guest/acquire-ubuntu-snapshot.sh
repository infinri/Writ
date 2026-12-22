#!/bin/bash
# Run as an ordinary owner account on an Ubuntu 24.04 amd64 networking host.
set -euo pipefail
if [[ "$#" -lt 6 || "$#" -gt 8 ]]; then
  echo "usage: $0 SNAPSHOT_UTC VERIFIED_BASE_QCOW2 BASE_SHA256 ARCHIVE_KEYRING KEYRING_SHA256 NEW_OUTPUT [--rust-regression] [--desktop-controls]" >&2
  exit 2
fi
timestamp=$1 base=$(realpath -e "$2") base_sha=$3 keyring=$(realpath -e "$4") key_sha=$5
output=$(realpath -m "$6")
shift 6
packages=(apparmor acl bubblewrap busybox-static git iproute2 python3 gcc libc6-dev libkeyutils1)
for option in "$@"; do
  case "$option" in
    --rust-regression)
      packages+=(build-essential pkg-config gpg)
      ;;
    --desktop-controls)
      packages+=(kbd polkitd xauth x11-utils x11-xserver-utils xvfb openssh-client gpg-agent
                 snapd weston xwayland xserver-xorg-core xserver-xorg-input-libinput
                 pipewire pipewire-pulse xdg-desktop-portal xdg-desktop-portal-gtk gnome-keyring)
      ;;
    *) printf 'unknown snapshot option: %s\n' "$option" >&2; exit 2 ;;
  esac
done
[[ $timestamp =~ ^[0-9]{8}T[0-9]{6}Z$ && $base_sha =~ ^[a-f0-9]{64}$ && $key_sha =~ ^[a-f0-9]{64}$ ]]
test "$(id -u)" -ne 0
test "$(dpkg --print-architecture)" = amd64
. /etc/os-release
test "$ID" = ubuntu && test "$VERSION_ID" = 24.04
printf '%s  %s\n' "$base_sha" "$base" "$key_sha" "$keyring" | sha256sum -c -
qemu-img info -f qcow2 --output=json "$base" |
  python3 -c 'import json,sys; i=json.load(sys.stdin); sys.exit("external image dependency") if i.get("backing-filename") or i.get("format-specific",{}).get("data",{}).get("data-file") else None'
umask 077
mkdir "$output"
work=$(mktemp -d)
mkdir -p "$output/debs" "$output/repository" "$work/lists/partial"
cp "$keyring" "$output/repository/archive-keyring.gpg"
guestfish --ro --format=qcow2 -a "$base" -i download /var/lib/dpkg/status "$output/base-status"
printf '%s\n' "$base_sha" > "$output/base-image.sha256"
printf '%s\n' "$timestamp" > "$output/snapshot-utc"
for suite in noble noble-updates noble-security; do
  printf 'deb [arch=amd64 signed-by=%s check-valid-until=no] https://snapshot.ubuntu.com/ubuntu/%s/ %s main restricted universe multiverse\n' \
    "$output/repository/archive-keyring.gpg" "$timestamp" "$suite"
done > "$work/sources.list"
sed "s@ signed-by=[^ ]*@ signed-by=archive-keyring.gpg@" "$work/sources.list" > "$output/repository/sources.list"
options=(
  -o "Dir::Etc::sourcelist=$work/sources.list" -o Dir::Etc::sourceparts=-
  -o "Dir::State::lists=$work/lists" -o "Dir::State::status=$output/base-status"
  -o "Dir::Cache::archives=$output/debs" -o APT::Architecture=amd64
  -o Acquire::AllowInsecureRepositories=false -o Acquire::AllowDowngradeToInsecureRepositories=false
  -o APT::Get::AllowUnauthenticated=false -o Acquire::Languages=none
)
# apt authenticates the signed snapshot indices and checks package bytes against them.
apt-get "${options[@]}" -o APT::Update::Error-Mode=any update
apt-get "${options[@]}" --no-install-recommends --no-remove --download-only -y install "${packages[@]}"
for suite in noble noble-updates noble-security; do
  releases=("$work"/lists/*_"$suite"_InRelease)
  test "${#releases[@]}" -eq 1 && test -f "${releases[0]}"
  gpgv --keyring "$output/repository/archive-keyring.gpg" "${releases[0]}"
  cp "${releases[0]}" "$output/repository/$suite.InRelease"
done
# Keep the authenticated apt index cache and solver transcript with the lock.
cp -a "$work/lists" "$output/repository/apt-lists"
apt-get "${options[@]}" --no-install-recommends --no-remove --simulate install "${packages[@]}" \
  > "$output/solver.txt"
shopt -s nullglob
debs=("$output"/debs/*.deb)
: > "$output/versions.tsv"
for deb in "${debs[@]}"; do
  printf '%s\t%s\t%s\t%s\n' "$(dpkg-deb -f "$deb" Package)" "$(dpkg-deb -f "$deb" Version)" \
    "$(dpkg-deb -f "$deb" Architecture)" "${deb##*/}" >> "$output/versions.tsv"
done
sort -o "$output/versions.tsv" "$output/versions.tsv"
printf '%s\n' "${packages[@]}" > "$output/requested-packages"
(
  cd "$output"
  find . -type f ! -name SHA256SUMS ! -name lock -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
  sha256sum -c SHA256SUMS
)
printf 'Authenticated snapshot manifest digest:\n'
sha256sum "$output/SHA256SUMS"
