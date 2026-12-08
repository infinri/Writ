#!/bin/sh
# Stage reviewed components at a new prefix. Activation is an explicit owner step.
set -eu
prefix=/opt/writ-ci-host-m5a12-r5
if [ "${1:-}" = "--check-stage" ] && [ "$#" -eq 2 ]; then
    prefix=$2
    case "$prefix" in
        /*) ;;
        *) exit 2 ;;
    esac
else
    test "$#" -eq 0
    test "$(id -u)" -eq 0
fi
bundle=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$bundle"
sha256sum -c SHA256SUMS
mkdir -m 0755 "$prefix"
trap 'rm -rf -- "$prefix"' EXIT
install -d -m 0755 "$prefix/host-supervised" "$prefix/bin"
for name in authority controller desktop_evidence admission_evidence trial_measurement descriptor_evidence job_denial_evidence fault_observations fault_evidence fault_package fault_publication fault_result gate_evidence guest_command host_adapter publish_status publisher_identity resolve_facts vm_backend watchdog; do
    install -m 0644 "$bundle/host-supervised/$name.py" "$prefix/host-supervised/"
done
install -m 0644 "$bundle/host-supervised/required-results.json" "$prefix/host-supervised/"
for verb in destroy-attempt request-absence-observation; do
    cat > "$prefix/bin/$verb" <<SCRIPT
#!/bin/sh
exec /usr/bin/python3 -EBs /opt/writ-ci-host/host-supervised/host_adapter.py "$verb" "\$@"
SCRIPT
    chmod 0755 "$prefix/bin/$verb"
done
install -d -m 0755 "$prefix/libexec"
for entry in execute-attempt:execute destroy-attempt:destroy request-absence-observation:request-observation; do
    verb=${entry%:*}
    operation=${entry#*:}
    cat > "$prefix/libexec/$verb" <<SCRIPT
#!/bin/sh
exec /usr/bin/python3 -EBs /opt/writ-ci-host/host-supervised/vm_backend.py "$operation" "\$@"
SCRIPT
    chmod 0755 "$prefix/libexec/$verb"
done
trap - EXIT
