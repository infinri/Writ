"""Ordinary-user Linux/KVM backend for the frozen writ-ref-1 profile."""
from contextlib import ExitStack, contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import tempfile
import time

BASE = "04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94"
GUEST = Path(__file__).with_name("reference_guest.sh")


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def data(path):
    return Path(path).read_text().strip()


def file_identities(c):
    result = []
    for key in ("base", "overlay", "seed_image", "ssh_config"):
        stat = Path(c[key]).stat()
        result.append((stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns))
    return result


def check_inputs(c):
    require(os.getuid() != 0, "ordinary host operator required")
    require(hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest() == c["machine_id_sha256"],
            "physical host differs from registered host")
    require(os.uname().release.split("-")[:2] == ["6.17.0", "40"] and
            "Ubuntu 24.04.3" in data("/etc/os-release"), "wrong reference OS")
    for path, expected in [(c["base"], BASE), (c["overlay"], c["overlay_sha256"]),
                           (c["seed_image"], c["seed_sha256"]), (c["ssh_config"], c["ssh_sha256"])]:
        with open(path, "rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == expected, f"changed input {path}")
    chain = json.loads(subprocess.check_output(["qemu-img", "info", "--backing-chain", "--output=json", c["overlay"]]))
    require(len(chain) == 2 and all(row["format"] == "qcow2" for row in chain)
            and Path(chain[1]["filename"]).resolve() == Path(c["base"]).resolve(), "unexpected backing chain")
    require(all(Path(c[k]).is_absolute() and "," not in c[k] for k in ("series", "overlay", "seed_image")),
            "absolute QEMU paths without commas required")


def cpus(s):
    result = set()
    for part in s.split(","):
        a, sep, b = part.partition("-")
        result.update(range(int(a), int(b if sep else a)+1))
    return result


def cpu_dir(cpu):
    return Path(f"/sys/devices/system/cpu/cpu{cpu}")


def host_guard(c):
    cores = c["vcpus"]
    require(len(cores) == len(set(cores)) == 2, "two distinct vCPU pins required")
    siblings = [cpus(data(cpu_dir(i)/"topology/thread_siblings_list")) for i in cores]
    packages = {}
    for cpu in sorted(os.sched_getaffinity(0) | cpus(data("/sys/devices/system/cpu/online"))):
        topology = cpu_dir(cpu)/"topology"
        key = (int(data(topology/"physical_package_id")), int(data(topology/"core_id")))
        packages.setdefault(key, []).append(cpu)
    boot = next(key for key, ids in packages.items() if 0 in ids)
    selected = [min(packages[k]) for k in sorted(packages) if k[0] == boot[0] and k != boot][:2]
    require(cores == selected, "wrong reserved physical CPU pair")
    require(siblings[0].isdisjoint(siblings[1]) and os.sched_getaffinity(0).isdisjoint(set.union(*siblings)),
            "collector or sibling placement violates reservation")
    require(os.uname().release == c["host_kernel"] and "AMD Ryzen 9 7940HS" in data("/proc/cpuinfo"),
            "reference host identity mismatch")
    require(data(c["ac_online"]) == "1" and data(c["boost"]) == "1" and all(
        data(cpu_dir(i)/"cpufreq/scaling_governor") == "performance" for i in cores), "wrong power policy")
    load = os.getloadavg()[0]
    temp = int(data(c["temperature_millidegrees"]))
    require(load < 1 and 0 < temp < 60000, f"pre-block load {load} or temperature {temp} outside profile")
    return dict(load=load, temperature_millidegrees=temp, siblings=[sorted(s) for s in siblings])


def cgroups(pid):
    line = next(l for l in data(f"/proc/{pid}/cgroup").splitlines() if l.startswith("0::"))
    base = Path("/sys/fs/cgroup")
    path = base/line[3:].lstrip("/")
    values = {}
    while True:
        if (path/"cpu.max").exists():
            require(data(path/"cpu.max").split()[0] == "max", f"CPU quota at {path}")
        stat = data(path/"cpu.stat")
        values[str(path)] = dict(line.split() for line in stat.splitlines())
        if path == base:
            return values
        path = path.parent


@contextmanager
def process(argv, log, **kw):
    # Bind direct children to this controller even on SIGKILL. Never target another VM.
    parent = os.getpid()
    libc = ctypes.CDLL(None)

    def bind_parent():
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
            os._exit(125)
        os.setsid()

    kw.setdefault("stdin", subprocess.DEVNULL)
    with log.open("xb") as out:
        proc = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, preexec_fn=bind_parent, **kw)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            log.with_suffix(log.suffix + ".exit").write_text(str(proc.returncode) + "\n")


def qmp_start(path, qemu, cores, end):
    while not path.exists():
        require(qemu.poll() is None and time.time() < end, "VM startup failed or timed out")
        time.sleep(.1)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(min(10, max(.1, end-time.time())))
        sock.connect(str(path))
        with sock.makefile("rwb") as conn:
            require("QMP" in json.loads(conn.readline()), "invalid QMP greeting")

            def command(name):
                conn.write(json.dumps({"execute": name}).encode()+b"\n")
                conn.flush()
                while True:
                    reply = json.loads(conn.readline())
                    if "event" not in reply:
                        require("return" in reply, f"QMP {name} failed: {reply}")
                        return reply["return"]

            command("qmp_capabilities")
            threads = sorted(command("query-cpus-fast"), key=lambda t: t["cpu-index"])
            require([t["cpu-index"] for t in threads] == [0, 1], "wrong guest topology")
            for thread, core in zip(threads, cores):
                tid = thread["thread-id"]
                require(Path(f"/proc/{qemu.pid}/task/{tid}").exists(), "unexpected vCPU thread")
                os.sched_setaffinity(tid, {core})
            command("cont")
            return [t["thread-id"] for t in threads]


def collect(c, plan, number, obs, end):
    pre = host_guard(c)
    cores = c["vcpus"]
    core_list = ",".join(map(str, cores))
    guest_series = c["guest_series"]
    guest_obs = f"{guest_series}/guest-telemetry-{number:03}"
    ssh = ["ssh", "-F", c["ssh_config"], "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", "ClearAllForwardings=yes", "-o", "Hostname=127.0.0.1", "-p", "22224", "-o", "ConnectTimeout=3", "writ-reference"]
    freq = ["turbostat", "--quiet", "--cpu", core_list, "--show", "CPU,Busy%,Bzy_MHz"]
    freq_check = subprocess.check_output([*freq, "sleep", "1"], stderr=subprocess.STDOUT, timeout=10)
    (obs/"frequency-check").write_bytes(freq_check)
    require(b"Bzy_MHz" in freq_check and any(w.replace(b".", b"").isdigit()
            for line in freq_check.splitlines()[1:] for w in line.split()), "missing physical frequency data")
    before = cgroups("self")
    (obs/"before.json").write_text(json.dumps(dict(preflight=pre, cgroups=before, interrupts=data("/proc/interrupts"),
        topology=subprocess.check_output(["lscpu", "-e"], text=True), memory=data("/proc/meminfo"),
        os_release=data("/etc/os-release"), kernel=os.uname().release, utc=time.time())))
    with ExitStack() as stack:
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        qmp = temp/"qmp"
        vm = ["qemu-system-x86_64", "-name", "writ-ref-1", "-machine", "q35,accel=kvm", "-cpu", "host",
              "-smp", "2", "-m", "4096", "-display", "none", "-serial", "stdio", "-monitor", "none",
              "-no-reboot", "-S", "-qmp", f"unix:{qmp},server=on,wait=off",
              "-drive", f"file={c['overlay']},if=virtio,format=qcow2,snapshot=on",
              "-drive", f"file={c['seed_image']},media=cdrom,format=raw,readonly=on",
              "-virtfs", f"local,path={c['series']},mount_tag=ccsec01,security_model=none",
              "-nic", "user,model=virtio-net-pci,restrict=on,hostfwd=tcp:127.0.0.1:22224-:22"]
        (obs/"qemu-argv.json").write_text(json.dumps(vm))
        qemu = stack.enter_context(process(vm, obs/"console.log"))
        tids = qmp_start(qmp, qemu, cores, end)
        # Only read-only SSH readiness probes may repeat. The workload is launched once.
        while True:
            require(qemu.poll() is None and time.time() < end, "guest readiness deadline missed")
            ready = subprocess.run([*ssh, "true"], capture_output=True, timeout=10)
            if ready.returncode == 0:
                break
            time.sleep(1)
        cmd = [guest_series, guest_obs, str(number), c["plan"], c["guest_tool"], c["guest_source"],
               c["guest_kernel"], c["guest_adapter"], c["guest_broker"]]
        if plan["role"] == "slowed":
            cmd.append(c["guest_slow_kernel"])
        clock_before = time.time_ns()
        guest_clock = subprocess.check_output([*ssh, "date -u +%s%N"], timeout=10, text=True)
        (obs/"clock.json").write_text(json.dumps(dict(host_before_ns=clock_before, guest_ns=int(guest_clock),
                                                       host_after_ns=time.time_ns())))
        pre = host_guard(c)
        (obs/"measurement-preflight.json").write_text(json.dumps(pre))
        freq_proc = stack.enter_context(process([*freq, "--interval", "1"], obs/"frequency.log"))
        require(time.time() < end, "window ended before guest launch")
        script = stack.enter_context(GUEST.open("rb"))
        proc = stack.enter_context(process([*ssh, shlex.join(["bash", "-s", "--", *cmd])],
                                           obs/"guest.log", stdin=script))
        with (obs/"host.jsonl").open("x", buffering=1) as stream:
            while True:
                require(time.time() < end and freq_proc.poll() is None and qemu.poll() is None,
                        "collector, VM or window ended")
                placement = [sorted(os.sched_getaffinity(t)) for t in tids]
                require(placement == [[i] for i in cores], "vCPU pin changed")
                print(json.dumps(dict(utc=time.time(), mono=time.monotonic_ns(), placement=placement,
                      temperature=int(data(c["temperature_millidegrees"])), pressure=data("/proc/pressure/cpu"),
                      schedstat=[data(f"/proc/{t}/schedstat") for t in tids])), file=stream)
                if proc.poll() is not None:
                    break
                time.sleep(1)
        after = cgroups(qemu.pid)
        (obs/"after.json").write_text(json.dumps(dict(utc=time.time(), cgroups=after,
            interrupts=data("/proc/interrupts"), guest_exit=proc.returncode, frequency_alive=freq_proc.poll() is None)))
        require(proc.returncode == 0, "guest preflight, measurement or collectors failed; see guest.log")
        require(all(after[k].get("nr_throttled") == v.get("nr_throttled") for k, v in before.items()),
                "host throttling observed")
    frequency = data(obs/"frequency.log")
    require("Bzy_MHz" in frequency and any(line.split() and line.split()[-1].replace(".", "", 1).isdigit()
            for line in frequency.splitlines()), "physical frequency samples missing")
    return data(Path(c["series"])/f"guest-telemetry-{number:03}"/"boot")
