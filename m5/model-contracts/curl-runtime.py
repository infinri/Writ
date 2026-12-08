#!/usr/bin/env python3
"""Inspect or verify the glibc load-time closure of an authenticated curl bundle."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess


CONTRACT = "writ-glibc-curl-runtime/2"
PROFILE_LIMIT = 65536
HASH = re.compile(r"[0-9a-f]{64}")
LOADER_ROW = re.compile(r"\s*(?:(\S+) => )?(?:(\S+) )?\((0x[0-9a-fA-F]{1,16})\)")
SONAME = re.compile(r"[A-Za-z0-9_+.-]+")
LIBRARIES = Path("/usr/lib/x86_64-linux-gnu")
INTERPRETER = Path("/lib64/ld-linux-x86-64.so.2")
TOOL = Path("/usr/bin/readelf")
ENVIRONMENT = {"LC_ALL": "C"}
OVERRIDES = re.compile(r"\((?:RPATH|RUNPATH|AUDIT|DEPAUDIT|FILTER|AUXILIARY)\)")


def file_digest(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"expected a regular runtime input: {path}")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(descriptor)
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise ValueError(f"runtime input changed during verification: {path}")
    return digest


def verify_digest(path, expected):
    if type(expected) is not str or HASH.fullmatch(expected) is None:
        raise ValueError(f"invalid reviewed SHA-256 for {path.name}")
    if file_digest(path) != expected:
        raise ValueError(f"file differs from the reviewed SHA-256: {path}")


def system_path(path, remaining_links=32):
    """Follow only root-controlled path components, including symlink targets."""
    if remaining_links == 0 or not path.is_absolute():
        raise ValueError(f"invalid distribution runtime path: {path}")
    current = Path("/")
    for part in path.parts[1:]:
        if part == "..":
            current = current.parent
            continue
        item = current / part
        mode = item.lstat()
        if mode.st_uid != 0 or (not stat.S_ISLNK(mode.st_mode) and mode.st_mode & 0o022):
            raise ValueError(f"mutable distribution runtime input: {item}")
        if stat.S_ISLNK(mode.st_mode):
            target = item.readlink()
            current = system_path(current / target, remaining_links - 1)
        else:
            current = item
    return current


def run_tool(arguments, directory, *, show_auxv=False):
    result = subprocess.run(
        arguments, env={**ENVIRONMENT, "LD_SHOW_AUXV": "1"} if show_auxv else ENVIRONMENT,
        cwd=directory,
        check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=10,
    )
    if result.stderr:
        raise ValueError(f"{arguments[0]} reported a diagnostic")
    return result.stdout


def dependencies(readelf, binary, *, executable=False):
    flags = ["-lW", "-dW"] if executable else ["-dW"]
    observed = run_tool([readelf, *flags, "--", binary], binary.parent)
    if executable and re.findall(r"\[Requesting program interpreter: ([^\]]+)\]", observed) != [
        str(INTERPRETER)
    ]:
        raise ValueError("unexpected executable interpreter")
    if OVERRIDES.search(observed):
        raise ValueError(f"unsupported library search or audit override: {binary}")
    needed = re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", observed)
    if observed.count("(NEEDED)") != len(needed) or any(
        SONAME.fullmatch(name) is None or name in {".", ".."} for name in needed
    ):
        raise ValueError(f"unrecognized dependency declaration: {binary}")
    return needed


def require_no_preload():
    # A system-wide preload affects both trusted tools and the explicit trace.
    preload = Path("/etc/ld.so.preload")
    system_path(preload.parent)
    if os.path.lexists(preload):
        raise ValueError("distribution runtime preloads are unsupported")


def static_closure(binary, reviewed=None):
    require_no_preload()
    readelf = system_path(TOOL)
    interpreter = system_path(INTERPRETER)
    library_directory = system_path(LIBRARIES)
    libraries = {}
    pending = [("interpreter", interpreter)]
    pending.extend((name, library_directory / name) for name in dependencies(readelf, binary, executable=True))
    while pending:
        name, path = pending.pop()
        if name in libraries or name == INTERPRETER.name:
            continue
        resolved = system_path(path)
        if resolved.parent != library_directory:
            raise ValueError(f"dynamic input is outside the distribution library directory: {resolved}")
        entry = {"path": str(resolved), "sha256": file_digest(resolved)}
        if reviewed is not None and entry != reviewed.get(name):
            raise ValueError(f"dynamic input differs from the reviewed runtime profile: {name}")
        libraries[name] = entry
        pending.extend((needed, library_directory / needed) for needed in dependencies(readelf, resolved))
    if "libcurl.so.4" not in libraries:
        raise ValueError("expected libcurl.so.4 in the static ELF closure")
    return libraries


def loader_command(libraries):
    return [libraries["interpreter"]["path"], "--inhibit-cache", "--library-path",
            str(LIBRARIES), "--glibc-hwcaps-mask", ""]


def trace_verified_closure(binary, libraries):
    require_no_preload()
    observed = run_tool(
        [*loader_command(libraries), "--list", binary], binary.parent, show_auxv=True,
    )
    traced = {}
    vdso = None
    vdso_seen = False
    addresses = set()
    listing = False
    for line in observed.splitlines():
        if not listing and re.fullmatch(r"AT_(?:[A-Z_0-9]+|\?\?\? \(0x[0-9a-f]+\)):.*", line):
            if line.startswith("AT_SYSINFO_EHDR:"):
                entry = re.fullmatch(r"AT_SYSINFO_EHDR:\s*(0x[0-9a-fA-F]{1,16})\s*", line)
                if vdso is not None:
                    raise ValueError("duplicate loader AT_SYSINFO_EHDR")
                if entry is None:
                    raise ValueError("invalid loader AT_SYSINFO_EHDR syntax")
                vdso = int(entry[1], 16)
                if not vdso:
                    raise ValueError("zero loader AT_SYSINFO_EHDR")
            continue
        listing = True
        match = LOADER_ROW.fullmatch(line)
        if match is None:
            raise ValueError("unresolved or unrecognized dynamic input")
        name, path, address = match.groups()
        address = int(address, 16)
        if not address or address in addresses:
            raise ValueError("invalid or duplicate loader mapping address")
        addresses.add(address)
        if name is None and path in (None, "linux-vdso.so.1"):
            shape = "unnamed" if path is None else "named"
            if vdso is None:
                raise ValueError(f"{shape} vDSO row has no loader AT_SYSINFO_EHDR")
            if address != vdso:
                raise ValueError(f"{shape} vDSO row differs from loader AT_SYSINFO_EHDR")
            if vdso_seen:
                raise ValueError("duplicate loader vDSO row")
            vdso_seen = True
            continue
        if name == str(INTERPRETER) or (name is None and path == str(INTERPRETER)):
            name = "interpreter"
        if (not path or not path.startswith("/") or not name or not SONAME.fullmatch(name)
                or name in traced or address == vdso):
            raise ValueError("unrecognized dynamic input in distro loader trace")
        traced[name] = str(system_path(Path(path)))
    if not vdso_seen:
        raise ValueError("missing vDSO mapping for loader AT_SYSINFO_EHDR")
    if traced != {name: entry["path"] for name, entry in libraries.items()}:
        raise ValueError("glibc trace differs from the reviewed static closure")


def trusted_bundle(bundle):
    bundle = bundle.resolve(strict=True)
    for directory in (bundle, *bundle.parents):
        info = directory.lstat()
        sticky_root = directory != bundle and info.st_uid == 0 and info.st_mode & stat.S_ISVTX
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or (info.st_mode & 0o022 and not sticky_root)):
            raise ValueError(f"mutable curl bundle path: {directory}")
    return bundle


def inspect(bundle, executable_digest, ca_digest, reviewed=None):
    binary = bundle / "curl"
    ca = bundle / "ca.pem"
    directory = bundle / "empty-ca-directory"
    for path in (binary, ca, directory):
        info = path.lstat()
        if info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
            raise ValueError(f"mutable curl bundle input: {path}")
    executable_mode = binary.lstat().st_mode
    if not executable_mode & 0o111 or executable_mode & (stat.S_ISUID | stat.S_ISGID):
        raise ValueError("expected an executable curl file without set-ID bits")
    verify_digest(binary, executable_digest)
    verify_digest(ca, ca_digest)
    if not stat.S_ISDIR(directory.lstat().st_mode) or any(directory.iterdir()):
        raise ValueError("expected the packaged empty CA directory")
    return {
        "contract": CONTRACT,
        "curl_sha256": executable_digest,
        "ca_sha256": ca_digest,
        "libraries": static_closure(binary, reviewed),
    }


def encode(profile):
    return (json.dumps(profile, indent=2, sort_keys=True) + "\n").encode()


def verify(bundle, profile, profile_digest):
    descriptor = os.open(profile, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("expected a regular runtime profile")
        raw = stream.read(PROFILE_LIMIT + 1)
    if not raw or len(raw) > PROFILE_LIMIT:
        raise ValueError("invalid runtime profile size")
    if HASH.fullmatch(profile_digest) is None or hashlib.sha256(raw).hexdigest() != profile_digest:
        raise ValueError("runtime profile differs from the reviewed SHA-256")
    expected = json.loads(raw)
    if (type(expected) is not dict or expected.get("contract") != CONTRACT
            or type(expected.get("libraries")) is not dict):
        raise ValueError("invalid curl runtime profile")
    bundle = trusted_bundle(bundle)
    actual = inspect(bundle, expected.get("curl_sha256"), expected.get("ca_sha256"), expected["libraries"])
    if raw != encode(actual):
        raise ValueError("curl runtime closure differs from the reviewed profile")
    trace_verified_closure(bundle / "curl", actual["libraries"])
    return [*loader_command(actual["libraries"]), str(bundle / "curl")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    mode = parser.add_subparsers(dest="mode", required=True)
    observe = mode.add_parser("observe", help="emit a candidate, for independent input review")
    observe.add_argument("--curl-sha256", required=True)
    observe.add_argument("--ca-sha256", required=True)
    check = mode.add_parser("verify", help="compare installed inputs with an independently reviewed profile")
    check.add_argument("profile", type=Path)
    check.add_argument("--profile-sha256", required=True)
    launch = mode.add_parser("launch", help="verify the installed profile and execute the reviewed curl")
    launch.add_argument("profile_sha256")
    launch.add_argument("curl_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        if args.mode == "observe":
            bundle = trusted_bundle(args.bundle)
            print(encode(inspect(bundle, args.curl_sha256, args.ca_sha256)).decode(), end="")
        elif args.mode == "launch":
            command = verify(args.bundle, args.bundle / "runtime-profile.json", args.profile_sha256)
            os.execve(command[0], [*command, *args.curl_args], {})
        else:
            verify(args.bundle, args.profile, args.profile_sha256)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"curl runtime verification failed: {error}\n")


if __name__ == "__main__":
    main()
