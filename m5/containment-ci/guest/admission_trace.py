"""Observe launcher process creation and cgroup changes inside a private tracefs instance."""
from contextlib import contextmanager
import base64
import zlib
from pathlib import Path
import re


from admission_evidence import LAUNCHER, TRACE_EVENTS, TRACE_LIMIT, trace_summary


ROOT = Path("/sys/kernel/tracing")
def loss_counts(instance):
    result = {}
    for path in sorted((instance / "per_cpu").glob("cpu[0-9]*/stats")):
        fields = dict(line.split(":", 1) for line in path.read_text().splitlines() if ":" in line)
        result[path.parent.name] = {key: int(fields[key].strip()) for key in (
            "overrun", "commit overrun", "dropped events",
        )}
    if not result or any(any(cpu.values()) for cpu in result.values()):
        raise ValueError("admission trace lost events")
    return result


@contextmanager
def admission_trace(attempt):
    if not re.fullmatch(r"[0-9a-f]{64}", attempt):
        raise ValueError("invalid admission trace attempt")
    mount = ROOT.resolve(strict=True)
    if not any(row.split(" - ")[0].split()[4] == str(mount) and row.split(" - ")[1].split()[0] == "tracefs"
               for row in Path("/proc/self/mountinfo").read_text().splitlines()):
        raise ValueError("designated guest tracefs is unavailable")
    instance = mount / "instances" / ("writ-admission-" + attempt)
    instance.mkdir()
    try:
        (instance / "tracing_on").write_text("0")
        (instance / "current_tracer").write_text("nop")
        (instance / "trace_clock").write_text("mono")
        (instance / "buffer_size_kb").write_text("1024")
        before = loss_counts(instance)
        online = Path("/sys/devices/system/cpu/online")
        cpu_ranges = online.read_text().strip()
        cpus = set()
        for item in cpu_ranges.split(","):
            ends = [int(value) for value in item.split("-")]
            cpus.update(range(ends[0], ends[-1] + 1))
        mask = int((instance / "tracing_cpumask").read_text().strip().replace(",", ""), 16)
        if not cpus or not all(mask & (1 << cpu) and f"cpu{cpu}" in before for cpu in cpus):
            raise ValueError("trace mask omits online CPUs")
        for event in TRACE_EVENTS:
            (instance / "events" / event / "enable").write_text("1")
        enabled_before = sorted(event for event in TRACE_EVENTS
                                if (instance / "events" / event / "enable").read_text().strip() == "1")
        if enabled_before != sorted(TRACE_EVENTS):
            raise ValueError("required tracepoints were not enabled")
        (instance / "tracing_on").write_text("1")
        (instance / "trace_marker").write_text(attempt + "-open")
        summary = {}
        yield summary
        (instance / "trace_marker").write_text(attempt + "-close")
        (instance / "tracing_on").write_text("0")
        after = loss_counts(instance)
        final_ranges = online.read_text().strip()
        final_mask = int((instance / "tracing_cpumask").read_text().strip().replace(",", ""), 16)
        enabled_after = sorted(event for event in TRACE_EVENTS
                               if (instance / "events" / event / "enable").read_text().strip() == "1")
        if (after != before or final_ranges != cpu_ranges or final_mask != mask or enabled_after != sorted(TRACE_EVENTS)):
            raise ValueError("admission trace coverage changed")
        with (instance / "trace").open("rb") as stream:
            data = stream.read(TRACE_LIMIT + 1)
        trace_summary(data, attempt)
        summary.update(raw_zlib_b64=base64.b64encode(zlib.compress(data)).decode("ascii"),
                       cpu_loss_before=before, cpu_loss_after=after,
                       settings_before={"online": cpu_ranges, "mask": hex(mask), "events": enabled_before},
                       settings_after={"online": final_ranges, "mask": hex(final_mask), "events": enabled_after})
    finally:
        try:
            (instance / "tracing_on").write_text("0")
        finally:
            instance.rmdir()
