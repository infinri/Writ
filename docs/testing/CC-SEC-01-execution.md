# Running the inactive CC-SEC-01 reference procedure

The production CI job still runs the original four-phase driver. Its historical exit 3 at ae010486 remains a latency failure. This procedure produces separate calibration, validation and timing evidence. A successful command cannot enable CI, discharge an earlier failure or award release acceptance. The statistical design and exact physical profile are in the [approved specification](CC-SEC-01-qualification-review.md).

## 1. Verify the host and freeze the inputs

Use an authenticated clean checkout of this implementation for the qualification script (Q) and a separate, clean measurement checkout (SRC). Start with SRC at 73c2842d9c10051d2c67ef29ef448258a5baafce. The runner imports the measured checkout's gateway, parity, phase and broker closure code. Review and freeze their identities for the candidate as well. Use Python 3.11+ and OpenSSL.

On the reference host verify the physical CPU, memory, kernel, firmware, microcode, AC power, governor, boost, core and SMT reservations, IRQ routing, housekeeping and absence of quotas through every host and guest cgroup ancestor. Verify the guest base digest, KVM/QEMU arguments, two one-to-one vCPU pins, prepared overlay, guest kernel, clock synchronization, scheduler trace permissions and host temperature and busy-frequency counters. Freeze one physical host and record the actual values, evidence digests and operator identity in profile.json. Set its boolean `reference_host_verified` to true only after independent review of the physical allocation. Approve and archive that exact file via the existing owner channel. The runner checks the file's digest across series. Physical reservation and owner identity require external verification.

Build the three ordinary binaries once per source from the project's pinned Rust/Cargo and CI release environment. Stage the locked dependencies and the vetted static SQLite 3.54.1-r2 library using the existing m1 toolchain installer. Use the CI SQLite include/library settings. Keep the toolchain, SQLite and source-tree identities with the binary hashes. For example, in Bash with an external CARGO_TARGET_DIR:

```bash
cd "$SRC"
cargo build --locked --release --example control_independence -p writ-kernel
cargo build --locked --release --example m1_line_adapter
cargo build --locked --release --example m3_line_adapter -p writ-ledger-sqlite
examples="$CARGO_TARGET_DIR/release/examples"
bins=(--kernel "$examples/control_independence" --adapter "$examples/m1_line_adapter" --broker "$examples/m3_line_adapter")
```

Prepare a fresh guest boot from the frozen overlay for every block. Mount the same durable evidence volume outside SRC at every boot. Keep a single writer per series. The plan, partial attempts and completed blocks must survive rollback. Freeze the reference and later candidate build provenance outside the guest. Supply the reviewed series seed and 120 scheduled operating periods before collecting each series.

## 2. Preregister the calibration

Set Q to the absolute path to m9/qualify_control_independence.py. Set SERIES to a new directory on the evidence volume and PROFILE to the verified file. Register the plan bytes, SHA-256, schedule and expected executable identities in the independent owner record. Preserve them outside the mutable evidence volume.

```bash
python3 "$Q" plan --role calibration --source "$SRC" "${bins[@]}" \
  --seed "$SEED" --profile "$PROFILE" --series "$SERIES"
sha256sum "$SERIES/plan.json"
```

Use the independently recorded SHA as PLAN for all block and analysis commands. Do not recompute it to accept a changed file.

## 3. Collect one complete block per scheduled boot

Use the [scheduled host controller](../../m9/reference/README.md) to execute the full preregistered series with a fresh guest per block. The commands below describe its guest workload and evidence contract. Once the controller owns a series, it is the sole writer.

Before each block on the host, record one-minute load < 1.0 and CPU temperature < 60 °C, topology and placement, IRQ and cgroup snapshots, guest steal counters and host/guest clock correlation. Verify all collectors before timing. From outside the reserved cores capture host per-core busy frequency and temperature at one-second intervals, vCPU scheduling, pressure and the same counters at end. Retain original traces, timestamps, trace-loss and collector exit statuses, including failed attempts. The collector must read real hardware counters. Guest-reported MHz cannot establish physical busy frequency.

On the fresh guest run the following once for the preregistered NUMBER in 1..120. TRACE is a new path outside the measurement checkout. The tool checks guest affinity, executable and source identity, prior block completion and unique boot ID. It claims the block directory before timing and waits ten seconds. Each phase uses the original live workload, including concurrent broker closure, SC-64 and its receipt checks. The slowed series additionally supplies the frozen --slow-kernel argument to both plan and block.

```bash
events=sched:sched_switch,sched:sched_wakeup,sched:sched_process_fork,sched:sched_process_exec,sched:sched_process_exit
perf record -a -C 0,1 --clockid mono -e "$events" -o "$TRACE" -- \
  taskset -c 0,1 "$SRC/m3/tools/run-with-clean-fds.sh" python3 "$Q" block \
  --series "$SERIES" --plan-sha256 "$PLAN" --number "$NUMBER" --source "$SRC" "${bins[@]}" "${slow_args[@]}"
```

Use an empty Bash array `slow_args=()` for ordinary runs. Restore the guest between blocks, and retain the append-only series directory. A functional mismatch stops the run. Preserve partial evidence on any error. Do not delete, replace or repeat a block.

For each block, archive its host and guest telemetry together as `NNN/telemetry.tar` under SERIES. Include raw perf data and loss counters, guest steal and cgroup throttle deltas, CPU placement, IRQ, host power/thermal/frequency and scheduling observations with clock alignment. Preserve the phase directories, broker outputs, parity, both serial receipt orders, reader counts, phase windows and all five process p95s. The block record binds the ordered phase summaries by digest. Archive the full raw evidence independently.

## 4. Review telemetry, reduce once and approve the margin

An independent reviewer validates the preregistered schedule, functional evidence, telemetry completeness, reserved profile throughout, no throttle or steal deltas, and plausibility of independent blocks. Inspect time-ordered differences for drift and carryover. Record missing telemetry, serial dependence or changed profile as incomplete. A reviewer creates review.json through the authenticated evidence channel with these fields:

* `plan` is the preregistered plan SHA-256 and `valid` is the reviewer's boolean disposition.
* `block_sha256` and `telemetry_sha256` are ordered arrays of 120 SHA-256 hex strings, computed over each original block.json and telemetry.tar respectively.
* Include reviewer identity, observations, evidence inventory and approval record. Verify the review's authenticity outside the analysis command. Digest checks verify the reviewed bytes.

```bash
python3 "$Q" analyze --series "$SERIES" --plan-sha256 "$PLAN" \
  --review "$REVIEW" --output "$REPORT"
sha256sum "$REPORT"
```

Archive every report. Exit zero denotes a completed calibration, a control behaving as expected, or a candidate clearing the timing comparison for its role. A blocked timing/control report returns a nonzero status. Missing or inconsistent inputs are errors. The calibration report includes all absolute paired differences and M in ns. Obtain explicit owner signature on the actual margin and manifest before controls or candidate measurement. Supply its verified JSON receipt as MARGIN_REVIEW with `approved: true`, `calibration` equal to the report's SHA-256, and integer `margin_ns` equal to M. Retain the signature in the authenticated evidence channel.

## 5. Validate both controls and collect the candidate

For the slowed control use a separate disposable build checkout of the exact reference revision. Generate the additional example there and build with the same toolchain and settings. Keep the measurement checkout clean. The generator inserts an independently timed wait of at least 2M + 1 ns inside the per-decision timing boundary. Only the loaded phase selects this executable. Freeze source, delay, compiled binary and ordinary binary digests before collection.

```bash
python3 "$Q" slow-source --source "$SRC" --calibration "$CAL" \
  --output "$SLOW_SRC/kernel/examples/cc_sec_01_slow.rs"
(cd "$SLOW_SRC" && cargo build --locked --release -p writ-kernel --example cc_sec_01_slow)
```

Repeat steps 2–4 for each role with its own new SERIES, schedule, seed and report. In the plan command replace `--role calibration` as follows:

| Series | Additional plan arguments | Required result |
| --- | --- | --- |
| known-good | `--role known-good --calibration "$CAL" --margin-review "$MARGIN_REVIEW"` | Original reference binaries, all three upper bounds ≤ M, functional identity |
| slowed | Same calibration and approval, `--role slowed --slow-kernel "$SLOW_BIN"` | Loaded upper bound > M with functional identity |
| candidate | Same calibration and approval, `--role candidate --controls "$GOOD_REPORT" "$SLOW_REPORT"` | Both distinct validated controls bound to this calibration, profile, margin approval and procedure. Use the frozen candidate SRC and candidate binaries. |

For slowed blocks set `slow_args=(--slow-kernel "$SLOW_BIN")`. For each condition the report retains all 120 signed condition-minus-idle differences, the fit count and the 73rd order statistic. One failed condition blocks timing qualification. Retain the original hosted results and separately collect the absolute no-I/O p95/p99, warm local adapter and minimal cold-start evidence against their strict budgets. Bring the signed host manifest, numeric margin approval, both control reports, raw evidence and remaining acceptance results to the owner. Enabling a gate requires a separate authorized change.

## Offline verification

### Qualification handoff for automation revision b4c83cbf

The controller and qualification suites passed 10 offline tests each, and the guest script passed Bash syntax validation. The approved design is ready for reference-host preparation. The production gate still uses its original procedure, including the recorded latency failure at ae010486.

| Owner | Outstanding live evidence or decision |
| --- | --- |
| Reference-host operator and independent profile reviewer | Reserve the specified physical host and cores, verify power, IRQs, quotas and placement, and sign off the frozen host and guest profile. Prepare the pinned KVM base, overlay, seed, SSH identity, durable evidence mount and working host/guest telemetry collectors. |
| Build and series operator | Freeze clean reference and candidate sources, toolchain, library and executable digests. Before each series register its seed, 120 UTC operating windows, plan and controller manifest digests independently. Retain each original attempt across fresh boots. |
| Calibration reviewer and margin owner | Collect 120 idle/idle calibration blocks, independently review raw telemetry and functional evidence, then sign the measured numeric margin and calibration digest before controls. |
| Control and candidate reviewers | Run separate 120-block known-good and deliberately slowed series. Require the known-good to clear all three bounds and the slowed control to exceed the loaded bound with functional identity. Bind both reviewed reports to the candidate plan. Collect and independently review its 120 blocks, including all functional checks and three timing bounds. Preserve incomplete series and original verdicts. |
| Release owner | Review independent no-I/O p95 and p99, warm-adapter p95 and cold-start measurements against the strict thresholds in the approved specification. Review the signed evidence package and explicitly decide on gate activation. |

Run `python3 -m unittest discover -s m9 -p test_qualify_control_independence.py -v` from the implementation checkout. The suite derives the ranks from exact binomial tails and checks the independent-calibration power calculations by combinatorial enumeration. Synthetic series exercise acceptance boundaries, control direction, historical timing rules, provenance, partial attempts and evidence integrity. These tests produce no qualification evidence.
