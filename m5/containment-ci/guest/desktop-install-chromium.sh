#!/bin/bash
# Install an authenticated, revision-pinned Chromium snap in a fresh desktop build guest.
set -euo pipefail
if [[ $# -ne 2 ]]; then
  echo "usage: $0 OFFLINE_MEDIA REVIEWED_DESKTOP_SNAP_MANIFEST_SHA256" >&2
  exit 2
fi
media=$(realpath -e -- "$1")
manifest="$media/desktop-snaps.tsv"
[[ $2 =~ ^[a-f0-9]{64}$ ]]
test "$(id -u)" = 0
systemd-detect-virt --vm --quiet
. /etc/os-release
test "$ID" = ubuntu && test "$VERSION_ID" = 24.04
test "$(ls -1 /sys/class/net)" = lo
marker=/etc/writ-disposable-vm
test ! -L "$marker"
test -f "$marker"
test "$(stat -c '%u:%a' "$marker")" = 0:644
test "$(cat "$marker")" = "$(printf '%s\n' writ-disposable-vm/1 name=writ-m5a12-qualification)"
test "$(findmnt -no OPTIONS --target "$media" | tr ',' '\n' | awk '$0 == "ro"')" = ro
test ! -L "$manifest"
test "$(sha256sum -- "$manifest" | cut -d ' ' -f1)" = "$2"
test -x /usr/bin/snap

mapfile -t rows < "$manifest"
(( ${#rows[@]} >= 2 && ${#rows[@]} <= 12 ))
declare -A names=()
for row in "${rows[@]}"; do
  IFS=$'\t' read -r name revision payload assertion extra <<< "$row"
  [[ $name =~ ^[a-z0-9-]{1,48}$ && $revision =~ ^[1-9][0-9]{0,9}$ ]]
  [[ $payload =~ ^[a-f0-9]{64}$ && $assertion =~ ^[a-f0-9]{64}$ && -z $extra ]]
  [[ $row == "$name"$'\t'"$revision"$'\t'"$payload"$'\t'"$assertion" ]]
  [[ ! -v names[$name] ]]
  names[$name]=$revision
  file="$media/${name}_$revision"
  for suffix in snap assert; do
    test -f "$file.$suffix"
    test ! -L "$file.$suffix"
  done
  test "$(sha256sum -- "$file.snap" | cut -d ' ' -f1)" = "$payload"
  test "$(sha256sum -- "$file.assert" | cut -d ' ' -f1)" = "$assertion"
done
[[ -v names[chromium] && ${rows[-1]} == chromium$'\t'* ]]
test ! -e /snap/bin/chromium
test ! -e /etc/writ/desktop-qualification-browser

for row in "${rows[@]}"; do
  IFS=$'\t' read -r name revision payload _ <<< "$row"
  file="$media/${name}_$revision"
  /usr/bin/snap ack "$file.assert"
  if installed=$(/usr/bin/snap list "$name" 2>/dev/null); then
    printf '%s\n' "$installed" | awk -v name="$name" -v rev="$revision" '
      NR == 2 && $1 == name && $3 == rev { ok=1 }
      END { exit !ok }
    '
  else
    /usr/bin/snap install "$file.snap"
  fi
  /usr/bin/snap list "$name" | awk -v name="$name" -v rev="$revision" '
    NR == 2 && $1 == name && $3 == rev && $NF !~ /devmode|classic/ { ok=1 }
    END { exit !ok }
  '
  test "$(sha256sum -- "/var/lib/snapd/snaps/${name}_$revision.snap" | cut -d ' ' -f1)" = "$payload"
done
test -x /snap/bin/chromium
test "$(readlink -f /snap/chromium/current)" = "/snap/chromium/${names[chromium]}"
test -d /etc/writ
(
  umask 077
  set -o noclobber
  printf 'writ-desktop-browser/1\n%s %s\n' "${names[chromium]}" "$2" > /etc/writ/desktop-qualification-browser
)
printf 'Installed signed Chromium revision %s\n' "${names[chromium]}"
