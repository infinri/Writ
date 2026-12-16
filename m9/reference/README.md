# CC-SEC-01 scheduled reference collection

One host command drives all 120 scheduled guest boots for **one** previously approved plan. Run each series separately. Independent host verification, the signed margin, both control dispositions, independent telemetry review and explicit activation retain their existing owners. The controller has no analyze, approve, replace-block or activate command. [Reference execution and approvals](../../docs/testing/CC-SEC-01-execution.md)

## Preregister once per series

Use the ordinary account on the already reserved reference host. The controller uses an ephemeral QEMU write layer over the verified prepared qcow2, read-only NoCloud seed, loopback-only port 22224 and the reviewed SSH alias writ-reference. The frozen guest must already mount the 9p tag ccsec01 at the absolute guest series path, with permission to write evidence. Only the series directory is shared. The sibling host journal, owner records, other series and SSH key stay outside it. Verify that these QEMU arguments and collector versions belong to the approved profile. A different hypervisor, storage transport, missing reservation or missing access requires an owner decision before collection. The command consumes existing resources. It does not provision a VM image, install tools or configure host CPU/IRQ, power or network policy.

The manifest is a JSON object with the following fields. Use actual absolute paths and the exact hashes from independent records. Archive the complete manifest and its SHA-256 with the series preregistration. Reuse the recorded digest for subsequent invocations.

| Fields | Contents |
| --- | --- |
| `series`, `plan`, `windows` | Durable host directory containing the original plan.json, its registered SHA-256, and 120 ordered nonoverlapping pairs of ISO-8601 UTC start/end times. Windows cover boot, preflight and guest collection. Choose their duration and spacing before observing timing. |
| `receipts` | Object with `profile` path for all roles. For controls and candidate add `calibration` and `margin_review` paths. For candidate add `controls`, both report paths in plan order. Verify signatures in the existing independent channel. The controller checks the bytes against the registered plan. |
| `implementation` | Object mapping orchestrate.py, reference_host.py and reference_guest.sh to SHA-256 values from the reviewed implementation. |
| `base`, `overlay`, `seed_image`, `ssh_config` | Absolute host paths. Base is the pinned Noble image. Overlay is the immutable prepared disk backed directly by that base. The reviewed SSH config pins the guest host key and identity. |
| `overlay_sha256`, `seed_sha256`, `ssh_sha256`, `machine_id_sha256` | Registered hashes of the prepared disk, seed, SSH config and exact bytes of the physical host's /etc/machine-id. |
| `host_kernel`, `vcpus` | Verified kernel release string and ordered pair of integers identifying the approved host logical CPUs. Start the controller with affinity to already allocated housekeeping CPUs outside both SMT sibling sets. |
| `ac_online`, `boost`, `temperature_millidegrees` | Verified absolute host sysfs paths for AC online, CPU boost and the physical package temperature in millidegrees Celsius. |
| `guest_series`, `guest_tool`, `guest_source`, `guest_kernel`, `guest_adapter`, `guest_broker` | Absolute paths inside the prepared guest for the mounted series, original qualification script, clean source checkout and three frozen executables. For the slowed control also supply `guest_slow_kernel`. |

Generate uniformly spaced windows offline if that is the preregistered schedule. Insert the resulting JSON array as the windows field. Irregular preregistered periods are also supported.

```bash
python3 m9/reference/orchestrate.py calendar "$FIRST_UTC" "$INTERVAL_SECONDS" "$WINDOW_SECONDS" > windows.json
python3 m9/reference/orchestrate.py check "$MANIFEST" "$REGISTERED_SHA256"
```

The check command reads manifests, receipts and existing evidence without booting a guest. Physical host/collector checks occur on the reserved host at execution. They supplement the independently reviewed host manifest.

## Future authorized operation

```bash
taskset -c "$HOUSEKEEPING_CPUS" python3 m9/reference/orchestrate.py run "$MANIFEST" "$REGISTERED_SHA256"
python3 m9/reference/orchestrate.py status "$MANIFEST" "$REGISTERED_SHA256"
```

The controller prints wait, collection and completion progress. Status reports the recorded completion prefix, current block, writer activity and phase summaries written. Status reads receipts without scanning large telemetry files during collection. Check, resume and inventory verify the archived bytes. The VM starts paused. Before releasing it the controller pins its own two vCPU threads and leaves the emulator, I/O and collectors on the housekeeping allocation. Only read-only guest readiness probes repeat. Each claimed block gets one workload invocation.

SIGINT, SIGTERM and SIGHUP request a pause. During a wait the controller exits before claiming the next block. During collection it drains and seals the current block before stopping. Resume with the same run command and original manifest digest. Start windows remain fixed. A missed window, failed preflight, collector/functional failure or interrupted claim holds the series, even if a block.json exists. Preserve the journal, guest directories and logs. Do not remove markers, shift periods, substitute another host or replay a block. On abrupt controller death the direct QEMU and collector processes are bound to the controller's lifetime. The host journal lives beside the series at SERIES.orchestration and survives guest rollback. Completion requires a sealed block and telemetry archive. An incomplete archive, ambiguous receipt or unexpected later block requires independent review.

After all 120 blocks, export the digest inventory:

```bash
python3 m9/reference/orchestrate.py inventory "$MANIFEST" "$REGISTERED_SHA256" > inventory.json
```

Deliver the inventory, original phase evidence, host journal and raw telemetry via the existing independent handoff. The inventory has no validity or approval field. The reviewer inspects actual evidence, determines whether the series is valid and supplies the separate authenticated review to the original analyzer. Keep historical failures and all four absolute performance requirements in the release record.

## Offline validation

```bash
python3 -m unittest discover -s m9/reference -p 'test_*.py' -v
python3 -m unittest discover -s m9 -p test_qualify_control_independence.py -v
bash -n m9/reference/reference_guest.sh
```

The orchestration tests substitute a clock and synthetic guest backend. The QMP test uses a local fake socket and mocks CPU pinning. They require no reference hardware or access credentials.
