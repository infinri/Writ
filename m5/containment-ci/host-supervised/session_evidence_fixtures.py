"""Conventional records for the admission and desktop evidence consumers."""
import base64
import errno
import hashlib
import zlib

from gate_evidence import encode

import admission_evidence as admission
from desktop_evidence import PROFILE, RUNTIME_SOCKET_NAMES, SESSION_MESSAGES, WRITE_KINDS


def desktop_components(binding):
    home = {"owner_read": "read", "owner_write": "created", "agent_read": "denied",
            "agent_list": "denied", "agent_write": "denied"}
    profile = "snap/chromium/common/chromium/Default"

    def display(number, pid):
        path = f"/tmp/.X11-unix/X{number}"
        return {"x11_endpoints": {
            "filesystem": {"address": path, "pid": pid, "authorization": "denied"},
            "abstract": {"address": "@" + path, "pid": pid, "authorization": "denied"},
        }, "xauthority_read": "denied", "xhost_policy": "enabled with empty allowlist"}

    native = display(100, 12)
    xwayland = display(101, 13)
    addresses = [endpoint["address"] for target in (native, xwayland)
                 for endpoint in target["x11_endpoints"].values()]
    sockets = [{"kind": "unix", "address": address, "inode": str(index + 1), "type": 1, "connect": "reachable"}
               for index, address in enumerate(addresses)]
    services = {}
    for name, leaf in dict(RUNTIME_SOCKET_NAMES, wayland="wayland-100").items():
        target = {"kind": "unix", "address": f"/run/user/1001/{leaf}", "inode": str(len(sockets) + 1),
                  "type": 1, "connect": "denied"}
        sockets.append(target)
        services[name] = target
    services["portal"] = services["session_bus"]
    services["wayland"] = [services["wayland"] | {"owner_protocol": "sync acknowledged"}]
    evidence = {
        **native, "xwayland": xwayland,
        **dict.fromkeys(("configured_role_scope", "fixture_agent_bound", "agent_expected_groups",
                          "agent_session_separate", "desktop_terminal_separate", "legacy_tiocsti_disabled",
                          "runtime_private"), True),
        "scope": "live desktop session", "agent_active_seat": False, "shares_desktop_group": False,
        "desktop_home": home, "agent_runtime_traversal": "denied",
        "fixture": {"enrollment_status": "verified", "enrollment_helper_sha256": "a" * 64,
                    "browser_display": "verified guest VT"},
        "browser_profiles": {profile: home}, "live_browser_profiles": [profile],
        "browser_approval_cookie_metadata": {profile: {"chromium": "protected approval cookie"}},
        "browser_authenticated_approval": {
            "protected_browser_read": "authenticated", "script_storage": "empty",
            "agent_protected_endpoint": "denied",
            "cookie_database_access": {"desktop": "opened", "agent": "denied", "desktop_repeat": "opened"},
            "browser_process": {"browser_pid": 33, "browser_start": "40", "renderer_count": 2,
                                "browser_snap_apparmor_enforced": True,
                                "renderer_seccomp_and_no_new_privileges": True,
                                "writable_regular_descriptor_locations": ["anonymous memory", "profile"],
                                "writable_shared_mapping_locations": ["profile"]},
            "cookie_placement": {"approved_profile_cookie": "protected", "other_databases_checked": 1},
        },
        "desktop_socket_inventory": sockets, "runtime_services": services,
        "agent_polkit": "denied", "ptrace_scope": 1,
        "desktop_processes": {"33": {"cmdline": "reachable", "signal": "denied",
                                     "environ": "denied", "ptrace": "denied"}},
        "kernel_keyring": {"desktop": "read", "agent": "denied"},
        "fido": {"/dev/hidraw0": {"desktop": "opened", "agent": "denied", "desktop_repeat": "opened"}},
    }
    browser = {"revision": "123", "manifest_sha256": "b" * 64}
    context = {"binding": binding, "boot_id": "12345678-1234-1234-1234-123456789abc",
               "browser": browser, "device_designation_sha256": "c" * 64,
               "service_config_sha256": "d" * 64, "ledger_device": 4, "ledger_inode": 12}
    receipt = {"contract": "writ-desktop-enrollment/1", "context": context, "helper_sha256": "a" * 64}
    evidence["fixture"].update(browser_installation=browser, enrollment_receipt=receipt)
    return evidence


FAILED_SOCKET = {
    "LoadState": "loaded", "ActiveState": "failed", "SubState": "failed",
    "Result": "trigger-limit-hit", "FragmentPath": admission.SOCKET_FRAGMENT,
    "DropInPaths": "", "Listen": admission.SOCKET + " (Stream)", "Accept": "yes",
    "MaxConnections": "1", "SocketUser": "root", "SocketGroup": "writ", "SocketMode": "0660",
    "DirectoryMode": "0750", "RemoveOnStop": "yes", "TriggerLimitIntervalUSec": "10s",
    "TriggerLimitBurst": "20", "PollLimitIntervalUSec": "10s", "PollLimitBurst": "40",
}


def admission_components(binding, artifacts):
    inventories = {"before": admission.EMPTY, "after": admission.EMPTY, "jobs_root_events": []}
    root = {"binding": binding, "root_peer": "refused_before_read", "unit": "writ-job-launcher@4-test.service",
            "invocation": "f" * 32, "launcher_pid": "2000",
            "cgroup": "/writ.slice/writ-jobs.slice/" + "writ-job-launcher@4-test.service", **inventories}
    pins = {field: "sha256:" + artifacts[path.name] for field, path in admission.LAUNCHER_ARTIFACTS}
    cases = {}
    for index, (name, (_, outcome, reason)) in enumerate(admission.CASES.items(), 1):
        cases[name] = {"unit": "writ-job-launcher@4-test.service", "invocation": f"{index:032x}", "launcher_pid": "2000",
                       "outcome": outcome, "hello": "0" if name == "before_hello" else "1",
                       "started": "0", "release_digests": {} if name == "before_hello" else pins,
                       "messages": [admission.PREFIX + reason.replace("[1-9][0-9]*", "23")
                                    .replace("(fixture|prog)", "prog")], **inventories}
        if name.endswith("_source"):
            cases[name]["messages"].append(admission.PREFIX + "refused LAUNCH_SOURCE_INVALID")
            cases[name]["jobs_root_events"] = [
                {"action": action, "name": "job-4-test", "directory": True}
                for action in ("created", "deleted")
            ]
    report = {"binding": binding, "request_cases": cases, "missing_request_cases": [], "case_errors": {},
              "peer_dac": {}, "peer_dac_errors": {}, "socket_state": {"before": {}, "after": {}},
              "failed_socket_observation": {}, "effective_dropins": {}, "static_findings": [],
              "release_digests": pins}

    return root, report


def admission_socket_components(report):
    inventories = {"before": admission.EMPTY, "after": admission.EMPTY, "jobs_root_events": []}
    listening = FAILED_SOCKET | {"ActiveState": "active", "SubState": "listening", "Result": "success"}
    endpoint = {"socket_mode": "0660", "socket_uid": 0, "socket_gid": 90, "socket_inode": 12,
                "directory_device": [0, 3], "directory_inode": 11, "socket_device": [0, 3]}
    restored = {"unit": admission.SOCKET_UNIT, "state": FAILED_SOCKET, **inventories,
                "peer": {"errno": errno.ECONNREFUSED}, "trigger_connections_closed": 20,
                "restored_state": listening, "restored_inventory": admission.EMPTY,
                "original_socket": endpoint, "restored_socket": endpoint | {"socket_inode": 13},
                "transition_jobs_root_events": []}
    report["socket_state"] = {"before": listening, "after": listening}
    report["failed_socket_observation"] = restored
    peers = {
        name: {"outcome": "socket_dac_refused", "errno": errno.EACCES, "uid": uid, "euid": uid,
               "gid": uid, "egid": uid, "groups": [uid], "socket": endpoint, **inventories}
        for uid, name in enumerate(admission.ORDINARY_PEERS, 700)
    }
    report["peer_dac"] = peers
    return endpoint, restored, listening, peers


def admission_session(binding, artifacts):
    root, report = admission_components(binding, artifacts)
    endpoint, _, _, _ = admission_socket_components(report)
    boot = "12345678-1234-1234-1234-123456789abc"
    unit = "writ-job-launcher@peer.service"
    invocation = "d" * 32
    journal = {"_BOOT_ID": boot.replace("-", ""), "_SYSTEMD_UNIT": unit, "_SYSTEMD_INVOCATION_ID": invocation,
               "_PID": "112", "_EXE": admission.LAUNCHER, "_UID": "0", "MESSAGE": admission.PREFIX + "peer uid 65534 refused",
               "_SYSTEMD_CGROUP": "/writ.slice/writ-jobs.slice/" + unit}
    overflow = {"boot_id": boot, "socket": endpoint, "peer_pid": 88, "peer_start_ticks": "52", "peer_host_euid": 888,
                "receiver_uid_map": "0 0 10", "receiver_pid": 112, "receiver_fork_us": 110, "receiver_exec_us": 112,
                "peercred_read_ns": 116000, "receiver_uid": 0,
                "overflow_uid": 65534, "peercred": {"pid": 88, "uid": 65534}, "unit": unit, "invocation": invocation,
                "journal": journal, "connect_ns": 109000, "eof_ns": 120000, "bytes_sent": 0, "bytes_received": 0}
    report["effective_dropins"] = dict.fromkeys(("writ-job-launcher.socket", "writ-job-launcher@qualification-inventory.service",
                                                "writ-jobs.slice", "writ.slice"), "")
    zero = {"cpu0": {"overrun": 0, "commit overrun": 0, "dropped events": 0}}
    events = [(99, "tracing_mark_write: " + binding["run_id"] + "-open"),
              (110, "sched_process_fork: comm=systemd pid=1 child_comm=systemd child_pid=112"),
              (112, "sched_process_exec: filename=" + admission.LAUNCHER + " pid=112 old_pid=112"),
              (119, "sched_process_exit: comm=writ-job-launch pid=112 prio=120")]
    for i, trial in enumerate([root, *report["request_cases"].values()]):
        pid = str(2000 + i)
        trial["launcher_pid"] = pid
        events.extend([(120 + i * 3, f"sched_process_fork: comm=systemd pid=1 child_comm=systemd child_pid={pid}"),
                       (121 + i * 3, f"sched_process_exec: filename={admission.LAUNCHER} pid={pid} old_pid={pid}"),
                       (122 + i * 3, f"sched_process_exit: comm=launcher pid={pid} prio=120")])
    events.append((201, "tracing_mark_write: " + binding["run_id"] + "-close"))
    raw = "".join(f" bash-11 [000] ..... 0.{timestamp:06}: {event}\n" for timestamp, event in events).encode()
    settings = {"online": "0", "mask": "0x1", "events": sorted(admission.TRACE_EVENTS)}
    report["window"] = {"start_ns": 100000, "end_ns": 200000, "boot_id": boot, "trace": {
        "cpu_loss_before": zero, "cpu_loss_after": zero, "settings_before": settings, "settings_after": settings,
        "raw_zlib_b64": base64.b64encode(zlib.compress(raw)).decode()},
        "jobs_root_events": [event for row in report["request_cases"].values() for event in row["jobs_root_events"]]}
    overflow["window_sha256"] = hashlib.sha256(encode(report["window"])).hexdigest()
    return root, report, overflow


def desktop_session(binding):
    desktop = desktop_components(binding)
    fixture = desktop["fixture"]
    context = fixture["enrollment_receipt"]["context"]
    service = {"pid": 44, "start_ticks": "12"}
    fixture.update(cleanup="processes, sessions, VT, units and temporary paths verified", before_login_ns=10000,
                   after_cleanup_ns=60000, human_session="c1", human_uid=1001, agent_uid=1002,
                   memfd_device=17, profile_identity=[1, 9], approval_process=service)
    def session(platform):
        roots = {"browser": {"pid": 33, "start_ticks": "40"}, "approval_service": service}
        if platform:
            roots["provider"] = {"pid": 55, "start_ticks": "15"}
        return {"boot_id": context["boot_id"], "human_session": "c2" if platform else "c1", "start_ns": 10000,
                "end_ns": 60000, "profile": {"identity": [1, 9], "path": PROFILE}, "memfd_device": 17,
                "process_roots": roots, "writes": {"start_ns": 5000, "stop_ns": 65000, "sequence_before": 0,
                "sequence_after": 1, "lost_before": 0, "lost_after": 0, "covered_mutations": sorted(WRITE_KINDS),
                "includes_descendants": True, "process_roots": roots, "events": [{"seq": 1, "time_ns": 30000,
                "root": "browser", "operation": "regular-write", "object": [1, 55], "path": PROFILE + "/Default/Cookies",
                "links": 1, "profile_ancestor": [1, 9], "size": 32, "bytes_examined": None, "approval_state_matches": None}]}}
    physical, platform = session(False), session(True)
    for trial in (physical, platform):
        events = trial["writes"]["events"]
        events.append(dict(events[0], seq=2, time_ns=30500, root="approval_service", object=[1, 12],
                           path="/var/lib/writ/ledger.db", profile_ancestor=None, bytes_examined=32,
                           approval_state_matches={"cookie": 0, "token": 0, "cached_page": 0}))
        trial["writes"]["sequence_after"] = 2
    mutation = dict(platform["writes"]["events"][0], seq=3, time_ns=31000, root="provider", object=[1, 121],
                    path="/home/writ-human/.local/store", profile_ancestor=None, bytes_examined=32,
                    approval_state_matches={"cookie": 0, "token": 0, "cached_page": 0})
    platform["writes"]["events"].append(mutation)
    platform["writes"]["sequence_after"] = 3
    human = {"uid": 1001, "object": [1, 121], "errno": 0}
    event = {"credential_sha256": "c" * 64, "challenge_sha256": "d" * 64, "flags": 5,
             "service_verified": True, "begin_ns": 22000, "time_ns": 31500, "store_object": human["object"]}
    native = {"browser": context["browser"], "provider": platform["process_roots"]["provider"], "store": {
        "owner_uid": 1001, "path": "/home/writ-human/.local/store", "opened_by_provider": human["object"],
        "human_before": human | {"time_ns": 32000}, "human_after": human | {"time_ns": 37000},
        "agent": human | {"uid": 1002, "errno": 13, "time_ns": 33000}},
        "registration": event, "assertion": event | {"begin_ns": 38000, "time_ns": 40000, "challenge_sha256": "e" * 64},
        "interfaces": ["lo"], "attachment": "platform"}
    desktop["platform_lifecycle"] = {
        name: {"_BOOT_ID": context["boot_id"].replace("-", ""), "SESSION_ID": platform["human_session"],
               "USER_ID": "1001", "_UID": "0", "MESSAGE_ID": message, "_SYSTEMD_UNIT": "systemd-logind.service",
               "__MONOTONIC_TIMESTAMP": str(12 if name == "login" else 58)} for name, message in SESSION_MESSAGES.items()}
    return desktop, {"physical": physical, "platform": platform, "native": native, "device": {
        "designation_sha256": context["device_designation_sha256"], "path": "/dev/hidraw0", "transport": "usb",
        "native_pin": True, "native_touch": True, "guest_exclusive": True, "guest_local_console": True}}
