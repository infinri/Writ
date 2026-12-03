#!/usr/bin/env bash
# Writ M5 reference-VM teardown (M5a-03, M5a-07; D-045 M5-D3, M5-D12). PREPARED, NOT RUN.
# Runs only inside the owner-designated disposable Ubuntu 24.04 VM.
#
# usage: teardown.sh --designated-vm NAME
#
# Reverses exactly what setup.sh recorded in /var/lib/writ-reference-vm.state, newest first:
# stops leftover probe and placeholder units, stops and removes the launcher units, unmounts
# the jobs filesystem and removes its fstab line, restores kernel.core_pattern and apport,
# unloads the AppArmor profiles, removes files and directories, users and groups, and purges
# packages only if setup installed them. Evidence
# under /root/writ-evidence is kept (copy it off the VM first); rolling the VM back to its
# snapshot is the stronger reset.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=common.sh
. "$here/common.sh"
writ_parse_designated "$@"
writ_guard "$WRIT_DESIGNATED"
[ "${#WRIT_ARGS[@]}" = 0 ] || { echo "unexpected arguments: ${WRIT_ARGS[*]}" >&2; exit 2; }
[ -f "$WRIT_STATE_FILE" ] || { echo "nothing to tear down ($WRIT_STATE_FILE absent)" >&2; exit 0; }

ev=$(evidence_dir teardown)
cp "$WRIT_STATE_FILE" "$ev/state-before.txt"
agent_user=$(state_setting agent_user)
cp "$WRIT_STATE_FILE" "$ev/state-copy.txt"

for unit in $(systemctl list-units --all --plain --no-legend 'writ-probe-*' 'writ-placeholder-*' 'writ-job-launcher@*' 'writ-escape-*' | awk '{print $1}'); do
  systemctl stop "$unit" || true
done

tac "$ev/state-copy.txt" | while read -r kind path extra; do
  case "$kind" in
    setting|unit|user|group|package|enable) ;;
    *)
      # M5a-13 L12: only the recorded writ locations, never a `..` or relative path.
      if ! writ_path_allowed "$kind" "$path"; then
        echo "refusing to touch unexpected $kind path $path" >&2
        continue
      fi ;;
  esac
  case "$kind" in
    setting) ;;
    file) rm -f -- "$path"
          case "$path" in /etc/systemd/system/*) systemctl daemon-reload || true ;; esac ;;
    unit)
      case "$path" in
        writ.service)
          if [ -f "/etc/systemd/system/$path" ]; then systemctl disable --now "$path" 2>/dev/null || true; fi ;;
        writ-job-launcher.socket|writ-job-launcher@.service|writ-jobs.slice|\
        writ-host.socket|writ-admin.socket|writ-approval.socket)
          if [ -f "/etc/systemd/system/$path" ]; then
            systemctl disable --now "$path" 2>/dev/null || true
            rm -f -- "/etc/systemd/system/$path"
            systemctl daemon-reload
          fi ;;
        *) echo "refusing to stop unexpected unit $path" >&2 ;;
      esac ;;
    mount) if mountpoint -q "$path"; then umount "$path"; fi ;;
    fstab)
      [ "$path" = /var/lib/writ-jobs ] && sed -i '\|^/var/lib/writ-jobs.img /var/lib/writ-jobs |d' /etc/fstab ;;
    sysctlfile)
      rm -f -- "$path"
      # The previous kernel.core_pattern, recorded as hex: every byte (underscores, spaces)
      # restored exactly (M5a-13 L12).
      case "$extra" in
        hex:?*)
          if old=$(writ_unhex "${extra#hex:}"); then
            sysctl -q -w "kernel.core_pattern=$old" || true
          else
            echo "refusing malformed recorded core_pattern $extra" >&2
          fi ;;
        *) echo "no recorded core_pattern to restore ($extra)" >&2 ;;
      esac ;;
    enable)
      if [ "$extra" = inactive ]; then
        systemctl enable "$path" || true
      else
        systemctl enable --now "$path" || true
      fi ;;
    apparmor)
      if [ -f "$path" ]; then apparmor_parser -R "$path" || true; fi
      rm -f -- "$path" ;;
    dir) rm -rf -- "$path" ;;
    user)
      if getent passwd "$path" >/dev/null; then
        # writ's home is /var/lib/writ (removed above); the agent user's home was created by setup.
        if [ "$path" = "$agent_user" ]; then userdel --remove "$path"; else userdel "$path"; fi
      fi ;;
    group) ;; # Removed after all recorded users, including for older setup journals.
    package) DEBIAN_FRONTEND=noninteractive apt-get purge -y "$path" ;;
    *) echo "unknown state entry: $kind $path" >&2 ;;
  esac
done

awk '$1 == "group" { print $2 }' "$ev/state-copy.txt" | while read -r group; do
  if getent group "$group" >/dev/null; then groupdel "$group"; fi
done

{
  for p in /var/lib/writ /etc/writ /run/writ /srv/writ /etc/tmpfiles.d/writ.conf "$WRIT_LIBEXEC" "$WRIT_APPARMOR_PROFILE" \
           /etc/writ-launcher /var/lib/writ-jobs /var/lib/writ-jobs.img /usr/lib/writ-runtime /run/writ-launcher \
           /etc/tmpfiles.d/writ-launcher.conf /etc/systemd/system/writ-job-launcher.socket \
           /etc/systemd/system/writ-job-launcher@.service /etc/systemd/system/writ-jobs.slice /etc/sysctl.d/60-writ-core.conf \
           /etc/systemd/system/writ.service /etc/systemd/system/writ-host.socket \
           /etc/systemd/system/writ-admin.socket /etc/systemd/system/writ-approval.socket; do
    if [ -e "$p" ] || [ -L "$p" ]; then echo "LEFT $p"; else echo "removed $p"; fi
  done
  if grep -q '^writ-bwrap ' /sys/kernel/security/apparmor/profiles 2>/dev/null; then echo "LEFT apparmor profile writ-bwrap"; else echo "removed apparmor profile writ-bwrap"; fi
  if grep -q '^writ-job-child ' /sys/kernel/security/apparmor/profiles 2>/dev/null; then echo "LEFT apparmor profile writ-job-child"; else echo "removed apparmor profile writ-job-child"; fi
  if grep -q '/var/lib/writ-jobs' /etc/fstab; then echo "LEFT fstab line /var/lib/writ-jobs"; else echo "removed fstab line /var/lib/writ-jobs"; fi
  while read -r kind name extra; do
    case "$kind" in
      user) database=passwd ;;
      group) database=group ;;
      *) continue ;;
    esac
    if getent "$database" "$name" >/dev/null; then echo "LEFT $kind $name"; else echo "removed $kind $name"; fi
  done < "$ev/state-copy.txt"
} | tee "$ev/after.txt"
! grep -q '^LEFT' "$ev/after.txt" || { echo "teardown incomplete; roll the VM back to its snapshot" >&2; exit 1; }
rm -f -- "$WRIT_STATE_FILE"
echo "teardown complete; evidence in $ev"
