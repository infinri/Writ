#!/usr/bin/env python3
"""Check the environment used by the real Rust regression tests."""

import ctypes
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys


def check_directory(path):
    uid = os.getuid()
    for component in (path, *path.parents):
        info = component.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, uid) or info.st_mode & 0o022:
            raise SystemExit(f"unsafe test directory component: {component}")
    if path.stat().st_uid != uid:
        raise SystemExit(f"test directory must belong to uid {uid}: {path}")


def check_filesystem(path):
    device = path.stat().st_dev
    uuid_dir = Path("/dev/disk/by-uuid")
    if not uuid_dir.is_dir():
        raise SystemExit("guest requires udev block-device UUIDs in /dev/disk/by-uuid")
    for entry in uuid_dir.iterdir():
        try:
            info = entry.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISBLK(info.st_mode) and info.st_rdev == device:
            uuid = entry.name
            break
    else:
        raise SystemExit(f"no block-device UUID for {path}")
    kind = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", path], text=True).strip()
    if kind == "ext4":
        block = Path(f"/sys/dev/block/{os.major(device)}:{os.minor(device)}").resolve(strict=True)
        if not Path(f"/proc/fs/jbd2/{block.name}-8").is_dir():
            raise SystemExit(f"ext4 journal is not observable for {path}")
    elif kind != "xfs":
        raise SystemExit(f"expected journaled ext4 or xfs, found {kind!r}")
    print(f"Guest filesystem: {kind}, UUID {uuid}", flush=True)


def check_acls(path):
    # Linux POSIX ACL version 2. Match the access and default ACLs in writ-keys.
    owner = (1, 6, -1)
    group = (4, 0, -1)
    other = (32, 0, -1)
    access = (owner, (2, 4, os.getuid() + 1), group, (16, 0, -1), other)
    default = (owner, group, other)
    acl_dir = path / "acl-dir"
    acl_dir.mkdir()
    file_path = acl_dir / "key"
    with file_path.open("xb") as key:
        for target, name, entries in (
            (key.fileno(), "system.posix_acl_access", access),
            (acl_dir, "system.posix_acl_default", default),
        ):
            acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHi", *entry) for entry in entries)
            os.setxattr(target, name, acl)
            if os.getxattr(target, name) != acl:
                raise SystemExit(f"{name} did not round-trip")
        if stat.S_IMODE(os.fstat(key.fileno()).st_mode) != 0o600:
            raise SystemExit("named access ACL did not retain key mode 0600")
    file_path.unlink()
    acl_dir.rmdir()
    print("Guest ACLs: named access and directory default ACLs round-tripped", flush=True)


def check_sockets(path):
    abstract = f"\0writ-rust-preflight-{os.getpid()}"
    for domain, address in (
        (socket.AF_INET, ("127.0.0.1", 0)),
        (socket.AF_UNIX, str(path / "socket")),
        (socket.AF_UNIX, abstract),
    ):
        with socket.socket(domain, socket.SOCK_STREAM) as listener:
            listener.settimeout(2)
            listener.bind(address)
            listener.listen()
            with socket.socket(domain, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(listener.getsockname())
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(2)
                    if domain == socket.AF_UNIX:
                        peercred = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                        if struct.unpack("=iII", peercred) != (os.getpid(), os.getuid(), os.getgid()):
                            raise SystemExit("Unix socket peer credentials do not identify this process")
                    client.sendall(b"W")
                    if peer.recv(1) != b"W":
                        raise SystemExit("socket probe received incorrect data")
    (path / "socket").unlink()
    first, second = socket.socketpair()
    with first, second:
        first.setsockopt(socket.SOL_SOCKET, socket.SO_RCVTIMEO, struct.pack("@ll", 2, 0))
        second.sendall(b"W")
        second.shutdown(socket.SHUT_WR)
        if first.recv(1) != b"W" or first.recv(1):
            raise SystemExit("Unix socket pair shutdown was not observed")
        with os.fdopen(os.pidfd_open(os.getpid()), "rb") as pidfd:
            # Linux x86_64 SYS_pidfd_getfd. Test the same process case as socket activation.
            libc = ctypes.CDLL(None, use_errno=True)
            duplicate = libc.syscall(438, pidfd.fileno(), first.fileno(), 0)
            if duplicate < 0:
                raise SystemExit(f"self pidfd_getfd failed: {os.strerror(ctypes.get_errno())}")
            os.close(duplicate)
    print("Guest sockets: loopback TCP, Unix peer credentials, socketpair timeout and I/O, self pidfd_getfd passed")


def main():
    path = Path(sys.argv[1])
    print(f"Guest kernel: Linux {os.uname().release}, test UID: {os.getuid()}", flush=True)
    for directory in (path, path / "tmp", path / "run"):
        check_directory(directory)
    check_filesystem(path)
    check_acls(path / "tmp")
    check_sockets(path / "run")


if __name__ == "__main__":
    main()
