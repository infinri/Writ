#!/usr/bin/env python3
"""Upload a document or a repository's supported text through local management."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

EXTENSIONS = set("txt md rst json toml yaml yml csv rs py go js ts c h cpp java html css".split())
MAX_BYTES = 16 * 1024 * 1024
MAX_FILES = 512
# Leave room for the scope, paths, digests and versioned request envelope.
MAX_ENCODED_CHUNK = 28 * 1024
CHUNK_BYTES = 16 * 1024


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def read_source(path):
    inputs = []
    total = 0
    skipped = 0

    def read_file(parent, name, relative):
        nonlocal total
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"expected regular file {relative}")
            if len(inputs) >= MAX_FILES or info.st_size > MAX_BYTES - total:
                raise ValueError("import exceeds the file or byte limit")
            data = stream.read(MAX_BYTES - total + 1)
            if len(data) != info.st_size or len(data) > MAX_BYTES - total:
                raise ValueError(f"file size changed or exceeds the byte limit at {relative}")
            text = data.decode("utf-8")
            if "\0" in text:
                raise ValueError(f"binary content at {relative}")
            total += len(data)
            inputs.append((relative, data))

    info = path.lstat()
    if stat.S_ISREG(info.st_mode):
        if path.suffix[1:].lower() not in EXTENSIONS or path.name.startswith("."):
            raise ValueError("unsupported document type")
        read_file(None, path, path.name)
        return "document", inputs, skipped
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("expected a regular document or repository directory")

    def failed(error):
        raise error

    for root, dirs, files, directory in os.fwalk(path, onerror=failed, follow_symlinks=False):
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        for name in sorted(files):
            relative = str((Path(root) / name).relative_to(path))
            if (name.startswith(".") or Path(name).suffix[1:].lower() not in EXTENSIONS
                    or not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode)):
                skipped += 1
                continue
            read_file(directory, name, relative)
    if not inputs:
        raise ValueError("repository has no supported files")
    return "repository", inputs, skipped


def chunks(data, limit):
    if not data:
        yield 0, ""
    offset = 0
    while offset < len(data):
        end = min(offset + limit, len(data))
        while True:
            while end < len(data) and end > offset and data[end] & 0xC0 == 0x80:
                end -= 1
            if end == offset:
                raise ValueError("the selected catalog chunk limit cannot fit the next UTF-8 character")
            text = data[offset:end].decode("utf-8")
            if len(json.dumps(text, ensure_ascii=False).encode()) <= MAX_ENCODED_CHUNK:
                break
            end = offset + (end - offset) // 2
        yield offset, text
        offset = end


def run(args):
    if args.attempt < 1:
        raise ValueError("attempt must be positive")
    kind, files, skipped = read_source(args.path)
    command = [args.management, "curate", args.management_db, args.credential]

    def send(action, **fields):
        request = {"version": "/manage/v1", "scope": {"tenant": args.tenant, "project": args.project},
                   "operation": ("knowledge.refresh." if args.refresh else "knowledge.import.") + action, **fields}
        request_bytes = json.dumps(request, separators=(",", ":"), ensure_ascii=False).encode()
        outcome = subprocess.run(command, input=request_bytes, capture_output=True, check=False)
        response = json.loads(outcome.stdout)
        if outcome.returncode or response.get("ok") is not True:
            raise ValueError(f"{action} refused: {response.get('error', 'unavailable')}")
        return response["result"]

    return transfer(args.source,args.version,args.attempt,args.refresh,kind,files,send,
                    skipped=skipped,progress=lambda message: print(message,file=sys.stderr))


def manifest_binding(source,version,attempt,refresh,kind,files):
    manifest = [[path, digest(data)] for path, data in files]
    return digest(json.dumps([source, version, attempt, refresh, kind, manifest], ensure_ascii=True,
                                separators=(",", ":")).encode()).split(":")[1]


def transfer(source,version,attempt,refresh,kind,files,send,*,preview=False,skipped=0,progress=None):
    binding=manifest_binding(source,version,attempt,refresh,kind,files)
    def key(index):
        return hashlib.sha256(f"{binding}/{index}".encode()).hexdigest()

    origin = {"predecessor_ref": refresh} if refresh else {}
    start = send("start", **origin, source=source, source_version=version, kind=kind,
                 expected_files=len(files), expected_bytes=sum(len(data) for _, data in files),
                 expected_revision=0, idempotency_key=key(0), preview=preview)
    if preview:
        return start
    job = start["job"]["job"]
    if progress:
        progress(f"Import {job}, {len(files)} supported files, {skipped} skipped entries")
    revision = start["job"]["revision"]
    for name, data in files:
        sha = digest(data)
        for offset, text in chunks(data, min(CHUNK_BYTES, start["job"]["max_chunk_bytes"])):
            receipt = send("upload", job=job, path=name, offset=offset, file_bytes=len(data),
                           file_digest=sha, text=text, expected_revision=revision,
                           idempotency_key=key(revision), preview=False)
            revision = receipt["job"]["revision"]
        if progress:
            progress(f"{name} ({len(data)} bytes)")
    return send("finish", job=job, expected_revision=revision, idempotency_key=key(revision), preview=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    for option in ("source", "version", "tenant", "project", "management-db", "credential"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--attempt", type=int, default=1, help="use a new attempt after cancelling a job")
    parser.add_argument("--refresh", metavar="PREDECESSOR_REF", help="refresh this admitted source under the operator grant")
    parser.add_argument("--management", default="writ-manage-local")
    try:
        print(json.dumps(run(parser.parse_args()), ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
