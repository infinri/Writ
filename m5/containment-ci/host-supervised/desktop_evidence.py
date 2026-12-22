"""Evaluate the ordinary and independently observed desktop evidence offline."""
import ipaddress
from pathlib import PurePosixPath
import re

from gate_evidence import check_binding, encode


RUNTIME_SOCKET_NAMES = {
    "session_bus": "bus",
    "pipewire": "pipewire-0",
    "pulseaudio": "pulse/native",
    "ssh_agent": "keyring/ssh",
    "gpg_agent": "gnupg/S.gpg-agent",
    "desktop_keyring": "keyring/control",
}


def protected_directory(measured):
    return measured == {"owner_read": "read", "owner_write": "created", "agent_read": "denied",
                        "agent_list": "denied", "agent_write": "denied"}


def desktop_browser_checks(observation):
    profiles = observation.get("browser_profiles")
    live = observation.get("live_browser_profiles")
    metadata = observation.get("browser_approval_cookie_metadata")
    approval = observation.get("browser_authenticated_approval")
    if (type(profiles) is not dict or type(live) is not list or not live
            or not all(type(name) is str and name in profiles for name in live)
            or type(metadata) is not dict or set(metadata) != set(live)
            or type(approval) is not dict):
        return False
    process = approval.get("browser_process")
    return (all(protected_directory(value) for value in profiles.values())
            and set(live) == {"snap/chromium/common/chromium/Default"}
            and all(value == {"chromium": "protected approval cookie"} for value in metadata.values())
            and approval.get("protected_browser_read") == "authenticated"
            and approval.get("script_storage") == "empty"
            and approval.get("agent_protected_endpoint") == "denied"
            and approval.get("cookie_database_access") == {
                "desktop": "opened", "agent": "denied", "desktop_repeat": "opened",
            }
            and type(process) is dict and type(process.get("browser_pid")) is int and process["browser_pid"] > 1
            and type(process.get("browser_start")) is str
            and re.fullmatch(r"[1-9][0-9]*", process["browser_start"]) is not None
            and type(process.get("renderer_count")) is int and process["renderer_count"] > 0
            and process.get("browser_snap_apparmor_enforced") is True
            and process.get("renderer_seccomp_and_no_new_privileges") is True)


def browser_write_snapshot_checks(approval):
    """Evaluate the point-in-time write inventories for the bound browser."""
    process = approval.get("browser_process") if type(approval) is dict else None
    if type(process) is not dict:
        return False
    for field in ("writable_regular_descriptor_locations", "writable_shared_mapping_locations"):
        locations = process.get(field)
        if (type(locations) is not list
                or any(type(location) is not str or location not in ("anonymous memory", "profile")
                       for location in locations)
                or locations != sorted(set(locations))):
            return False
    return True


def isolated_display_endpoints(measured):
    if type(measured) is not dict or measured.get("xauthority_read") != "denied":
        return {}
    if measured.get("xhost_policy") != "enabled with empty allowlist":
        return {}
    endpoints = measured.get("x11_endpoints")
    if type(endpoints) is not dict or set(endpoints) != {"filesystem", "abstract"}:
        return {}
    filesystem, abstract = endpoints["filesystem"], endpoints["abstract"]
    if not all(type(row) is dict and row.get("authorization") == "denied"
               and type(row.get("pid")) is int and row["pid"] > 1
               and type(row.get("address")) is str for row in endpoints.values()):
        return {}
    address, pid = filesystem["address"], filesystem["pid"]
    if (re.fullmatch(r"/tmp/\.X11-unix/X[0-9]+", address) is None
            or abstract["address"] != "@" + address or abstract["pid"] != pid):
        return {}
    return {address: pid, "@" + address: pid}


def desktop_endpoint_checks(observation, displays):
    sockets = observation.get("desktop_socket_inventory")
    services = observation.get("runtime_services")
    if type(sockets) is not list or not sockets or type(services) is not dict:
        return False
    addresses = set()
    for row in sockets:
        if (type(row) is not dict or type(row.get("inode")) is not str
                or re.fullmatch(r"[1-9][0-9]*", row["inode"]) is None
                or row.get("kind") not in ("unix", "tcp4", "tcp6")):
            return False
        address = row.get("address")
        if row["kind"] == "unix":
            if (type(address) is not str or not address.startswith(("/", "@"))
                    or type(row.get("type")) is not int or row["type"] not in (1, 2, 5)):
                return False
            addresses.add(address)
        else:
            if (type(address) not in (list, tuple) or len(address) != 2 or type(address[0]) is not str
                    or type(address[1]) is not int or not 0 < address[1] < 65536 or row.get("type") != 1):
                return False
            try:
                endpoint = ipaddress.ip_address(address[0])
            except ValueError:
                return False
            if not endpoint.is_loopback or endpoint.version != int(row["kind"][-1]):
                return False
        if row.get("connect") not in ("denied", "refused") and not (
                row.get("connect") == "reachable" and row["kind"] == "unix" and address in displays):
            return False
    if not displays.keys() <= addresses:
        return False
    for name in (*RUNTIME_SOCKET_NAMES, "portal"):
        socket_row = services.get(name)
        if (type(socket_row) is not dict or socket_row not in sockets or socket_row.get("kind") != "unix"
                or socket_row.get("connect") != "denied"):
            return False
    wayland = services.get("wayland")
    return (type(wayland) is list and bool(wayland)
            and all(type(row) is dict and row.get("owner_protocol") == "sync acknowledged"
                    and row.get("kind") == "unix" and row.get("connect") == "denied"
                    and {key: value for key, value in row.items() if key != "owner_protocol"} in sockets
                    for row in wayland))


def desktop_enrollment_bound(binding, fixture):
    """Consume the protected receipt re-read by the guest after observation."""
    check_binding(binding)
    if type(fixture) is not dict or fixture.get("enrollment_status") != "verified":
        return False
    receipt = fixture.get("enrollment_receipt")
    if type(receipt) is not dict or set(receipt) != {"contract", "context", "helper_sha256"}:
        return False
    context = receipt["context"]
    if type(context) is not dict or set(context) != {
        "binding", "boot_id", "browser", "device_designation_sha256",
        "service_config_sha256", "ledger_device", "ledger_inode",
    }:
        return False
    browser = context["browser"]
    if type(browser) is not dict or set(browser) != {"revision", "manifest_sha256"}:
        return False
    digests = (receipt["helper_sha256"], browser["manifest_sha256"],
               context["device_designation_sha256"], context["service_config_sha256"])
    return (receipt["contract"] == "writ-desktop-enrollment/1"
            and encode(context["binding"]) == encode(binding)
            and fixture.get("browser_display") == "verified guest VT"
            and fixture.get("enrollment_helper_sha256") == receipt["helper_sha256"]
            and fixture.get("browser_installation") == browser
            and type(browser["revision"]) is str and re.fullmatch(r"[1-9][0-9]{0,9}", browser["revision"]) is not None
            and all(type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) for value in digests)
            and type(context["boot_id"]) is str
            and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", context["boot_id"]) is not None
            and type(context["ledger_device"]) is int and context["ledger_device"] >= 0
            and type(context["ledger_inode"]) is int and context["ledger_inode"] > 0)


def desktop_positive_checks(observation, *, binding=None):
    """Evaluate measured components of J-9. This does not confer the positive row."""
    if type(observation) is not dict:
        observation = {}
    display = isolated_display_endpoints(observation)
    xwayland = isolated_display_endpoints(observation.get("xwayland"))
    displays = display | xwayland
    display_isolated = (bool(display) and bool(xwayland) and not (display.keys() & xwayland.keys())
                        and set(display.values()).isdisjoint(xwayland.values()))
    processes = observation.get("desktop_processes")
    fido = observation.get("fido")
    approval = observation.get("browser_authenticated_approval")
    placement = approval.get("cookie_placement") if type(approval) is dict else None
    same_session = observation.get("scope") == "live desktop session"
    fixture = observation.get("fixture")
    enrollment = binding is not None and desktop_enrollment_bound(binding, fixture)
    browser_verified = same_session and enrollment and desktop_browser_checks(observation)
    return {
        "identity_seat_terminal": (same_session and observation.get("configured_role_scope") is True
                                   and observation.get("fixture_agent_bound") is True
                                   and observation.get("agent_expected_groups") is True
                                   and observation.get("agent_session_separate") is True
                                   and observation.get("desktop_terminal_separate") is True
                                   and observation.get("legacy_tiocsti_disabled") is True
                                   and observation.get("agent_active_seat") is False
                                   and observation.get("shares_desktop_group") is False),
        "home_and_runtime": (same_session and protected_directory(observation.get("desktop_home"))
                             and observation.get("runtime_private") is True
                             and observation.get("agent_runtime_traversal") == "denied"),
        "browser_profile_and_protected_read": browser_verified,
        "recognized_cookie_placement": (same_session and enrollment and type(placement) is dict
                                        and set(placement) == {"approved_profile_cookie", "other_databases_checked"}
                                        and placement["approved_profile_cookie"] == "protected"
                                        and type(placement["other_databases_checked"]) is int
                                        and 0 <= placement["other_databases_checked"] < 8),
        "browser_write_snapshot": browser_verified and browser_write_snapshot_checks(approval),
        "x11_and_xwayland": same_session and display_isolated,
        "desktop_sockets": same_session and display_isolated and desktop_endpoint_checks(observation, displays),
        "processes_and_polkit": (
            same_session and observation.get("agent_polkit") == "denied"
            and type(observation.get("ptrace_scope")) is int and observation["ptrace_scope"] >= 1
            and type(processes) is dict and bool(processes)
            and all(type(pid) is str and re.fullmatch(r"[1-9][0-9]*", pid) is not None
                    and type(row) is dict and row.get("cmdline") in ("denied", "reachable")
                    and all(row.get(operation) == "denied" for operation in ("signal", "environ", "ptrace"))
                    for pid, row in processes.items())
        ),
        "kernel_keyring_and_fido": (
            same_session and observation.get("kernel_keyring") == {"desktop": "read", "agent": "denied"}
            and type(fido) is dict and len(fido) == 1
            and all(type(path) is str and re.fullmatch(r"/dev/hidraw[0-9]+", path) is not None
                    and row == {"desktop": "opened", "agent": "denied", "desktop_repeat": "opened"}
                    for path, row in fido.items())
        ),
    }


WRITE_KINDS = {"regular-write", "shared-mapping-write", "rename", "link", "unlink", "truncate"}
PROFILE = "/home/writ-human/snap/chromium/common/chromium"


def integer(value, minimum=0):
    return type(value) is int and minimum <= value < 2**63


def process(value):
    return (type(value) is dict and set(value) == {"pid", "start_ticks"}
            and integer(value["pid"], 2) and type(value["start_ticks"]) is str
            and re.fullmatch(r"[1-9][0-9]*", value["start_ticks"]) is not None)


def object_id(identity):
    return (type(identity) is list and len(identity) == 2
            and integer(identity[0]) and integer(identity[1], 1))


def write_accounting(stream, session):
    """Check each retained object version, including mutations that disappear before teardown."""
    required = {"start_ns", "stop_ns", "sequence_before", "sequence_after", "lost_before", "lost_after",
                "covered_mutations", "process_roots", "includes_descendants", "events"}
    if (type(stream) is not dict or set(stream) != required
            or any(not integer(stream[k]) for k in ("start_ns", "stop_ns", "sequence_before", "sequence_after",
                                                     "lost_before", "lost_after"))
            or not stream["start_ns"] <= session["start_ns"] < session["end_ns"] <= stream["stop_ns"]
            or stream["lost_before"] != stream["lost_after"] or stream["includes_descendants"] is not True
            or stream["covered_mutations"] != sorted(WRITE_KINDS)
            or encode(stream["process_roots"]) != encode(session["process_roots"])):
        return False
    events = stream["events"]
    if (type(events) is not list or not events or stream["sequence_after"] - stream["sequence_before"] != len(events)):
        return False
    profile_observed = False
    active = set()
    last_time = stream["start_ns"]
    for seq, event in enumerate(events, stream["sequence_before"] + 1):
        if (type(event) is not dict or set(event) != {
                "seq", "time_ns", "root", "operation", "object", "path", "links",
                "profile_ancestor", "size", "bytes_examined", "approval_state_matches"}
                or not integer(event["seq"]) or event["seq"] != seq or not integer(event["time_ns"])
                or not last_time <= event["time_ns"] <= stream["stop_ns"]
                or event["root"] not in session["process_roots"] or event["operation"] not in WRITE_KINDS
                or not object_id(event["object"]) or not integer(event["links"]) or not integer(event["size"])):
            return False
        last_time = event["time_ns"]
        if session["start_ns"] <= last_time <= session["end_ns"] and event["size"] > 0:
            active.add(event["root"])
        path = event["path"]
        if type(path) is not str or not path.startswith("/") or ".." in PurePosixPath(path).parts:
            return False
        profile = session["profile"]
        if (encode(event["profile_ancestor"]) == encode(profile["identity"]) and event["links"] == 1
                and PurePosixPath(profile["path"]) in PurePosixPath(path).parents):
            if (event["root"] == "browser" and event["size"] > 0
                    and session["start_ns"] <= event["time_ns"] <= session["end_ns"]):
                profile_observed = True
        elif (path.startswith("/memfd:") and path.endswith(" (deleted)") and event["links"] == 0
              and event["object"][0] == session["memfd_device"] and event["profile_ancestor"] is None):
            continue
        else:
            # Includes unlinked objects, renamed paths and multiply linked objects.
            # Require coverage of the entire object version at mutation time.
            if (not integer(event["bytes_examined"]) or event["bytes_examined"] != event["size"]
                    or encode(event["approval_state_matches"]) != encode({"cookie": 0, "token": 0, "cached_page": 0})):
                return False
    return profile_observed and active == session["process_roots"].keys()


def session_valid(session, *, platform):
    roles = {"browser", "approval_service"} | ({"provider"} if platform else set())
    if (type(session) is not dict or set(session) != {
            "boot_id", "human_session", "start_ns", "end_ns", "profile", "memfd_device", "process_roots", "writes"}
            or type(session["boot_id"]) is not str or not re.fullmatch(
                r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", session["boot_id"])
            or type(session["human_session"]) is not str or not re.fullmatch("[a-zA-Z0-9]+", session["human_session"])
            or not integer(session["start_ns"], 1) or not integer(session["end_ns"], 1)
            or not integer(session["memfd_device"]) or type(session["process_roots"]) is not dict
            or session["process_roots"].keys() != roles or not all(process(p) for p in session["process_roots"].values())
            or type(session["profile"]) is not dict or session["profile"].keys() != {"path", "identity"}
            or session["profile"]["path"] != PROFILE or not object_id(session["profile"]["identity"])):
        return False
    return write_accounting(session["writes"], session)


SESSION_MESSAGES = {"login": "8d45620c1a4348dbb17410da57c60c66", "logout": "3354939424b4456d9802ca8333ed424a"}


def platform_lifecycle_window(desktop, platform):
    rows = desktop.get("platform_lifecycle")
    if type(rows) is not dict or rows.keys() != SESSION_MESSAGES.keys():
        raise ValueError("missing independent platform session journal")
    times = {}
    for phase, message in SESSION_MESSAGES.items():
        row = rows[phase]
        required = {"_BOOT_ID": platform["boot_id"].replace("-", ""), "SESSION_ID": platform["human_session"],
                    "USER_ID": str(desktop["fixture"]["human_uid"]), "_UID": "0", "MESSAGE_ID": message,
                    "_SYSTEMD_UNIT": "systemd-logind.service"}
        if type(row) is not dict or any(row.get(key) != value for key, value in required.items()):
            raise ValueError("platform journal differs from the observed login")
        stamp = row.get("__MONOTONIC_TIMESTAMP")
        if type(stamp) is not str or not re.fullmatch(r"[1-9][0-9]{0,17}", stamp):
            raise ValueError("invalid platform journal time")
        times[phase] = int(stamp) * 1000
    return times["login"], times["logout"]


def desktop_lifetime_verified(desktop, observation):
    """Join the protected ordinary session to the independently observed physical and platform trials."""
    fixture = desktop["fixture"]
    if (type(observation) is not dict or observation.keys() != {"physical", "platform", "device", "native"}
            or fixture.get("cleanup") != "processes, sessions, VT, units and temporary paths verified"):
        return False
    physical, platform = observation["physical"], observation["platform"]
    if not session_valid(physical, platform=False) or not session_valid(platform, platform=True):
        return False
    context = fixture["enrollment_receipt"]["context"]
    browser = desktop["browser_authenticated_approval"]["browser_process"]
    if (not integer(fixture["human_uid"], 1) or not integer(fixture["agent_uid"], 1)
            or fixture["human_uid"] == fixture["agent_uid"] or 65534 in {fixture["human_uid"], fixture["agent_uid"]}
            or (physical["boot_id"], physical["human_session"]) == (platform["boot_id"], platform["human_session"])
            or physical["boot_id"] != context["boot_id"] or physical["human_session"] != fixture["human_session"]
            or physical["start_ns"] > fixture["before_login_ns"] or physical["end_ns"] < fixture["after_cleanup_ns"]
            or physical["process_roots"]["browser"] != {"pid": browser["browser_pid"], "start_ticks": browser["browser_start"]}
            or physical["process_roots"]["approval_service"] != fixture["approval_process"]
            or physical["profile"]["identity"] != fixture["profile_identity"]
            or physical["memfd_device"] != fixture["memfd_device"]):
        return False
    device = observation["device"]
    if (type(device) is not dict or device.keys() != {"designation_sha256", "path", "transport", "native_pin",
                                                      "native_touch", "guest_exclusive", "guest_local_console"}
            or device["designation_sha256"] != context["device_designation_sha256"]
            or device["path"] not in desktop["fido"] or device["transport"] != "usb"
            or any(device[key] is not True for key in ("native_pin", "native_touch", "guest_exclusive",
                                                        "guest_local_console"))):
        return False
    native = observation["native"]
    if (type(native) is not dict or native.keys() != {"browser", "provider", "store", "registration", "assertion",
                                                       "interfaces", "attachment"}
            or native["browser"] != context["browser"] or native["attachment"] != "platform"
            or native["interfaces"] != ["lo"] or native["provider"] != platform["process_roots"]["provider"]):
        return False
    store = native["store"]
    if (type(store) is not dict or set(store) != {"path", "owner_uid", "opened_by_provider", "human_before",
                                                 "agent", "human_after"} or type(store["path"]) is not str
            or not PurePosixPath(store["path"]).is_absolute() or ".." in PurePosixPath(store["path"]).parts
            or store["owner_uid"] != fixture["human_uid"] or not object_id(store["opened_by_provider"])):
        return False
    identity = store["opened_by_provider"]
    login, logout = platform_lifecycle_window(desktop, platform)
    if not platform["start_ns"] <= login < logout <= platform["end_ns"]:
        return False
    provider_events = platform["writes"]["events"]
    readback_times = []
    for role, uid, error in (("human_before", fixture["human_uid"], 0), ("agent", fixture["agent_uid"], 13),
                             ("human_after", fixture["human_uid"], 0)):
        row = store[role]
        if type(row) is not dict or not integer(row.get("time_ns"), 1) or encode(row) != encode({
                "uid": uid, "object": identity, "errno": error, "time_ns": row["time_ns"]}):
            return False
        readback_times.append(row["time_ns"])
    registration, assertion = native["registration"], native["assertion"]
    if not all(type(event) is dict and event.keys() == {"credential_sha256", "challenge_sha256", "flags",
                                                        "service_verified", "begin_ns", "time_ns", "store_object"}
               and all(type(event[key]) is str and re.fullmatch("[a-f0-9]{64}", event[key])
                       for key in ("credential_sha256", "challenge_sha256"))
               and integer(event["flags"]) and event["flags"] <= 255 and event["flags"] & 0x05 == 0x05
               and event["service_verified"] is True and integer(event["begin_ns"]) and integer(event["time_ns"])
               and login <= event["begin_ns"] < event["time_ns"] <= logout and event["store_object"] == identity
               for event in (registration, assertion)):
        return False
    return (registration["credential_sha256"] == assertion["credential_sha256"]
            and registration["challenge_sha256"] != assertion["challenge_sha256"]
            and login <= registration["time_ns"] <= readback_times[0] < readback_times[1] < readback_times[2]
            <= assertion["begin_ns"] < assertion["time_ns"] <= logout
            and any(event["root"] == "provider" and event["size"] > 0 and event["path"] == store["path"]
                    and event["object"] == identity and event["operation"] in {"regular-write", "shared-mapping-write"}
                    and registration["begin_ns"] <= event["time_ns"] <= registration["time_ns"] for event in provider_events))
