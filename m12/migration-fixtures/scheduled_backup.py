"""Run a scheduled stopped-owner capture or print its unprivileged Linux service/timer."""
import argparse
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace

from migration_plan import unique_fields
import recover_local_stores as recovery

PERIODS = {"hourly": (3600, "*-*-* *:00:00 UTC"), "daily": (86400, "*-*-* 00:00:00 UTC")}
REQUIRED = {"profile", "recipient", "scratch", "ledger", "effects", "snapshots", "directory"}
OPTIONAL = {"recall", "catalog", *recovery.management_recovery.DATABASES}


def trusted_location(path):
    recovery.require(path.is_absolute() and path.resolve(strict=True) == path, "invalid owner path")
    for parent in path.parents:
        info = parent.stat()
        sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
        recovery.require(info.st_uid in (0, os.geteuid()) and (not info.st_mode & 0o022 or sticky),
                         "parent is writable by another account")


def load(path):
    trusted_location(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        recovery.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
                         and not info.st_mode & 0o077, "private owner schedule required")
        raw = stream.read(16385)
    recovery.require(len(raw) <= 16384, "oversized schedule")
    config = json.loads(raw, object_pairs_hook=unique_fields)
    fields = REQUIRED | {"contract", "period", "profile_sha256"}
    recovery.require(isinstance(config, dict) and fields <= config.keys() <= fields | OPTIONAL
                     and config["contract"] == "writ-local-backup-schedule/1" and config["period"] in PERIODS
                     and isinstance(config["profile_sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", config["profile_sha256"]),
                     "invalid schedule")
    paths = {}
    for key in REQUIRED | OPTIONAL:
        if key in config:
            value = Path(config[key])
            recovery.require(value.is_absolute() and ".." not in value.parts, "absolute owner input required")
            paths[key] = value
        else:
            paths[key] = None
    directory = paths.pop("directory")
    for output in (directory, paths["scratch"]):
        trusted_location(output)
        recovery.require(stat.S_ISDIR(recovery.owned_path(output, private=True).st_mode),
                         "private archive and scratch directories required")
    return (config["period"], hashlib.sha256(raw).hexdigest(), directory,
            SimpleNamespace(mode="capture", profile_sha256=config["profile_sha256"],
                            control_verifier=Path(__file__).resolve().parents[2] / "bin/writ-manage-local", **paths))


def capture(args, directory, pin, period, now):
    width = PERIODS[period][0]
    slot = int(now) // width * width
    final = directory / str(slot)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = os.fstat(fd)
        recovery.require(os.path.samestat(identity, recovery.owned_path(directory, private=True)),
                         "archive directory changed")
        binding = {"contract":"writ-scheduled-capture/1", "period_start":slot,
                   "schedule_sha256":pin, "profile_sha256":args.profile_sha256}
        if not final.exists():
            with TemporaryDirectory(dir=directory) as scratch:
                publication = Path(scratch) / "capture"
                publication.mkdir(mode=0o700)
                args.destination = publication / "archive.cms"
                report = recovery.run(args)
                receipt = publication / "receipt.json"
                with receipt.open("x") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    json.dump(binding | report | {"capture_started_at": int(now)}, stream, sort_keys=True)
                    stream.flush()
                    os.fsync(stream.fileno())
                recovery.sync(publication)
                recovery.require(os.path.samestat(identity, directory.lstat()), "archive directory changed")
                publication.rename(final)
        recovery.require(stat.S_ISDIR(recovery.owned_path(final, private=True).st_mode)
                         and {f.name for f in final.iterdir()} == {"receipt.json", "archive.cms"},
                         "unexpected existing capture")
        receipt, archive = final / "receipt.json", final / "archive.cms"
        recovery.checked_file(receipt, 2048)
        prior = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
        profile = recovery.read_profile(args.profile, args.profile_sha256)
        recovery.checked_file(archive, profile["max_bytes"] + 65536)
        begun = prior.get("capture_started_at") if isinstance(prior, dict) else None
        recovery.require(type(begun) is int and slot <= begun < slot + width
                         and prior == binding | {"archive_sha256":recovery.digest(archive), "capture_started_at":begun},
                         "existing capture or configuration differs")
        os.fsync(fd)
        return prior
    finally:
        os.close(fd)


def unit_arg(arg):
    # systemd expands specifiers, variables and C escapes inside ExecStart arguments.
    text = str(arg)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("unsupported unit path")
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def unit(kind, config, period):
    if kind == "timer":
        return ("[Unit]\nDescription=Scheduled Writ local backup\n\n"
                f"[Timer]\nOnCalendar={PERIODS[period][1]}\nPersistent=true\n\n"
                "[Install]\nWantedBy=timers.target\n")
    return ("[Unit]\nDescription=Capture the configured stopped Writ owners\n\n"
            "[Service]\nType=oneshot\nUMask=0077\nNoNewPrivileges=true\n"
            f"ExecStart=/usr/bin/python3 -E -s -S -B {unit_arg(Path(__file__).resolve())} "
            f"capture {unit_arg(config)} --period {period}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("service", "timer", "capture"))
    parser.add_argument("config", type=Path)
    parser.add_argument("--period", choices=PERIODS, help="require the cadence in the generated service")
    opts = parser.parse_args()
    try:
        period, pin, directory, settings = load(opts.config)
        recovery.require(opts.period in (None, period), "timer cadence differs")
        if opts.action == "capture":
            print(json.dumps(capture(settings, directory, pin, period, time.time()), sort_keys=True))
        else:
            sys.stdout.write(unit(opts.action, opts.config, period))
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, subprocess.SubprocessError):
        parser.exit(1, "scheduled backup unavailable; check source ownership, profile and period receipt\n")
