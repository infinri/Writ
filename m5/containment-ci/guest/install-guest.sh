#!/bin/sh
set -eu
if [ "$#" -ne 3 ]; then
    test "$#" -eq 4 && test "$4" = fault || exit 2
fi
test -f "$2"
source_root=$(realpath -e "$3")
printf '%s\n' "$1" | grep -Eq '^[a-f0-9]{40}$'
test "$(id -u)" -eq 0
systemd-detect-virt --vm --quiet
. /etc/os-release
test "$ID" = ubuntu
test "$VERSION_ID" = 24.04
test ! -L /etc/writ-disposable-vm
test "$(stat -c '%u:%a' /etc/writ-disposable-vm)" = 0:644
test "$(cat /etc/writ-disposable-vm)" = "$(printf '%s\n' writ-disposable-vm/1 name=writ-m5a12-qualification)"
test -f /var/lib/writ-reference-vm.state
test -x /usr/local/libexec/writ/writ-probe
test ! -e /opt/writ-ci/guest
bundle=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
(cd "$bundle" && sha256sum -c SHA256SUMS)
install -d -m 0755 /opt/writ-ci/guest
install -m 0644 "$source_root/guest/run_matrix.py" "$source_root/guest/launcher_checks.py" "$source_root/guest/desktop_observe.py" "$source_root/guest/desktop_x11.py" "$source_root/host-supervised/gate_evidence.py" \
    "$source_root/host-supervised/desktop_evidence.py" "$source_root/host-supervised/admission_evidence.py" "$source_root/host-supervised/trial_measurement.py" "$source_root/host-supervised/descriptor_evidence.py" "$source_root/host-supervised/job_denial_evidence.py" "$source_root/host-supervised/fault_observations.py" \
    "$source_root/guest/launcher_measure.py" "$source_root/guest/runner_client.py" "$source_root/guest/broker_crash.py" \
    "$source_root/guest/reference_observe.py" "$source_root/guest/deployment_report.py" "$source_root/guest/desktop_fixture.py" \
    "$source_root/guest/desktop_browser.py" "$source_root/guest/desktop_enrollment.py" \
    "$source_root/guest/fault_seed.py" "$source_root/guest/peer_control.py" "$source_root/guest/job_denial.py" "$source_root/guest/job_identity.py" "$source_root/guest/launcher_admission.py" "$source_root/guest/admission_trace.py" \
    "$source_root/host-supervised/required-results.json" /opt/writ-ci/guest/
install -m 0644 "$2" /opt/writ-ci/guest/launch-client.py
printf '%s\n' "$1" > /opt/writ-ci/guest/source-revision
if [ "$#" -eq 4 ]; then
    test -x /opt/writ-ci/fault/writ-job-launcher
    test -x /opt/writ-ci/fault/writ-cgroup-exec
    install -m 0644 "$source_root/guest/fault_qualification.py" \
        "$source_root/guest/launcher_admission_control.py" "$source_root/guest/job_identity_control.py" \
        "$source_root/guest/namespace_control.py" "$source_root/guest/job_denial_experiment.py" /opt/writ-ci/guest/
    install -m 0644 "$source_root/guest/writ-ci-fault-qualification.service" /etc/systemd/system/
else
    install -m 0644 "$source_root/guest/writ-ci-containment.service" /etc/systemd/system/
fi
