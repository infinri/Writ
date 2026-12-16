#!/usr/bin/env bash
# Invoked once via pinned SSH, with the durable ccsec01 share already mounted.
set -euo pipefail
umask 077
series=$1 obs=$2 number=$3 plan=$4 tool=$5 src=$6 kernel=$7 adapter=$8 broker=$9
slow=()
if [[ $# == 10 ]]; then slow=(--slow-kernel "${10}"); fi
test "$(hostname)" = writ-ref-1
test "$(systemd-detect-virt --vm)" = kvm
test ! -e /etc/writ-disposable-vm
test "$(findmnt -n -o SOURCE --mountpoint "$series")" = ccsec01
test "$(findmnt -n -o FSTYPE --mountpoint "$series")" = 9p
test "$(nproc)" = 2
test "$(sha256sum "$series/plan.json" | cut -d' ' -f1)" = "$plan"
test -f "$obs/attempt.json"
cat /proc/sys/kernel/random/boot_id > "$obs/boot"
lscpu -e > "$obs/guest-topology"
snapshot() {
  local dir group
  group=$(sed -n 's/^0:://p' /proc/self/cgroup)
  test -n "$group"
  dir="/sys/fs/cgroup${group%/}"
  while [[ $dir = /sys/fs/cgroup* ]]; do
    if [[ -e $dir/cpu.max ]]; then
      read -r quota period < "$dir/cpu.max"
      test "$quota" = max
    fi
    printf '%s ' "$dir"
    awk '$1 == "nr_throttled" {printf "%s", $2}' "$dir/cpu.stat"
    echo
    dir=${dir%/*}
  done
  awk '$1 == "cpu" {print "steal", $9}' /proc/stat
}
snapshot > "$obs/guest-before"
date -u --iso-8601=ns > "$obs/guest-start.utc"
cat /proc/uptime /proc/pressure/cpu /proc/interrupts > "$obs/guest-start-counters"
events=sched:sched_switch,sched:sched_wakeup,sched:sched_process_fork,sched:sched_process_exec,sched:sched_process_exit
perf record -a -C 0,1 --clockid mono -e "$events" -o "$obs/preflight.perf" -- true
status=0
perf record -a -C 0,1 --clockid mono -e "$events" -o "$obs/guest.perf" -- \
  taskset -c 0,1 "$src/m3/tools/run-with-clean-fds.sh" python3 "$tool" block \
  --series "$series" --plan-sha256 "$plan" --number "$number" --source "$src" \
  --kernel "$kernel" --adapter "$adapter" --broker "$broker" "${slow[@]}" || status=$?
printf '%d\n' "$status" > "$obs/perf-exit"
date -u --iso-8601=ns > "$obs/guest-end.utc"
cat /proc/uptime /proc/pressure/cpu /proc/interrupts > "$obs/guest-end-counters"
snapshot > "$obs/guest-after"
cmp "$obs/guest-before" "$obs/guest-after"
test "$status" = 0
perf script -D -i "$obs/guest.perf" | awk '/PERF_RECORD_LOST/ {print; lost++} END {print "lost records", lost+0; exit (lost != 0)}' > "$obs/trace-loss"
sync -f "$obs"
