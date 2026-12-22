"""Coordinate separately encrypted product catalogs through their own SQLite recovery operators."""
import argparse
from contextlib import closing, ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZIP_STORED

from management_recovery import checkpoint_db, private_source
from migration_plan import unique_fields
from recover_local_stores import checked_file, copy_bounded, digest, openssl, require, sync
from sqlite_preflight import schema_objects

ROOT=Path(__file__).resolve().parents[2]
SCHEMAS={
    "key-custody": (0x574b4331,"m9/key_custody.sql"),
    "project-disposition": (0x57504431,"m9/project_disposition.sql"),
    "installer-integration": (0x57494331,"m9/integration_configuration.sql"),
    "contract-registry": (0x57524331,"m6/management/src/contract_registry.sql"),
}
PRIMARY={"local":"m12/migration-fixtures/recover_local_stores.py","enterprise":"m10/postgres/native_recovery.py"}
HEX=re.compile(r"[0-9a-f]{64}\Z")
NAME=re.compile(r"[A-Za-z0-9._-]{1,64}\Z")


def pinned(path, pin):
    checked_file(path,65536)
    raw=path.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==pin,"profile differs")
    return json.loads(raw,object_pairs_hook=unique_fields)


def profile(args):
    p=pinned(args.profile,args.profile_sha256)
    require(set(p)=={"contract","name","kind","cut","logical_sha256","recipient_sha256","max_bytes"}
            and p["contract"]=="writ-owned-catalog-recovery/1" and p["kind"] in SCHEMAS
            and NAME.fullmatch(p["name"]) and HEX.fullmatch(p["cut"])
            and HEX.fullmatch(p["logical_sha256"]) and HEX.fullmatch(p["recipient_sha256"])
            and type(p["max_bytes"]) is int and 0<p["max_bytes"]<2**63-65536,"invalid owner profile")
    return p


def private_dir(path):
    info=path.lstat()
    require(path.is_absolute() and stat.S_ISDIR(info.st_mode) and info.st_uid==os.geteuid()
            and not info.st_mode & 0o077, "private recovery directory required")


def publish(source,target,limit):
    private_dir(target.parent)
    with TemporaryDirectory(dir=target.parent) as scratch:
        copy=Path(scratch)/"generation"
        with source.open("rb") as left,copy.open("xb") as right:
            copy_bounded(left,right,limit)
        copy.chmod(0o600)
        sync(copy)
        os.link(copy,target)
        sync(target.parent)


def verify(db,p):
    app,sql=SCHEMAS[p["kind"]]
    version=db.execute("PRAGMA user_version").fetchone()[0]
    require(db.execute("PRAGMA application_id").fetchone()==(app,) and
            (version==1 or p["kind"]=="contract-registry" and version==2), "catalog owner differs")
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript((ROOT/sql).read_text())
        if p["kind"]=="contract-registry" and version==2:
            expected.executescript((ROOT/"m6/management/src/pack_registry.sql").read_text())
        require(schema_objects(db)==schema_objects(expected),"catalog schema differs")
    require(db.execute("PRAGMA integrity_check(1)").fetchone()==("ok",)
            and db.execute("PRAGMA foreign_key_check").fetchone() is None
            and checkpoint_db(db)==p["logical_sha256"],"catalog state differs")


def prepared_recipient(args,work,p):
    checked_file(args.recipient,65536,private=False)
    recipient=work/"recipient.pem"
    recipient.write_bytes(args.recipient.read_bytes())
    require(digest(recipient)==p["recipient_sha256"],"recipient differs")
    return recipient


def peer_uid(channel):
    return struct.unpack("3i",channel.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]


def exchange(channel, value):
    data=json.dumps(value,separators=(",",":")).encode()
    require(len(data)<=4096,"message too large")
    channel.sendall(struct.pack(">I",len(data))+data)


def receive(channel):
    def read(count):
        buf=bytearray()
        while len(buf)<count:
            chunk=channel.recv(count-len(buf))
            require(chunk,"recovery owner disconnected")
            buf.extend(chunk)
        return buf
    length=struct.unpack(">I",read(4))[0]
    require(0<length<=4096,"invalid owner message")
    return json.loads(read(length),object_pairs_hook=unique_fields)


def frozen_capture(args, p, work, peer=None, nonce=None):
    source=args.database.absolute()
    before=private_source(source)
    with closing(sqlite3.connect(source.as_uri()+"?mode=rw",uri=True,timeout=0)) as fence:
        fence.execute("PRAGMA trusted_schema=OFF")
        fence.execute("BEGIN IMMEDIATE")
        require(fence.execute("PRAGMA page_count").fetchone()[0]*fence.execute("PRAGMA page_size").fetchone()[0]
                <=p["max_bytes"],"catalog exceeds budget")
        verify(fence,p)
        snapshot=work/"owner.sqlite"
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=0)) as reader, closing(sqlite3.connect(snapshot)) as dest:
            reader.execute("PRAGMA trusted_schema=OFF")
            reader.backup(dest)
            # Remove unallocated/deleted payloads before any encrypted publication.
            dest.execute("PRAGMA trusted_schema=OFF")
            dest.execute("VACUUM")
            verify(dest,p)
        require(snapshot.stat().st_size<=p["max_bytes"] and os.path.samestat(before,source.lstat()),"owner changed")
        archive=work/"owner.zip"
        with ZipFile(archive,"x",compression=ZIP_STORED) as zipped:
            zipped.writestr("profile.sha256",args.profile_sha256)
            zipped.write(snapshot,"owner.sqlite")
        cert=prepared_recipient(args,work,p)
        sealed=work/"sealed"
        openssl(["-encrypt","-binary","-aes-256-gcm","-outform","DER","-in",archive,"-out",sealed,
                 "-recip",cert,"-keyopt","rsa_padding_mode:oaep","-keyopt","rsa_oaep_md:sha256"])
        publish(sealed,args.destination,p["max_bytes"]+65536)
        receipt={"name":p["name"],"profile_sha256":args.profile_sha256,"archive_sha256":digest(sealed)}
        if peer is not None:
            exchange(peer,{"nonce":nonce,"frozen":receipt})
            require(receive(peer)=={"finish":nonce} and os.path.samestat(before,source.lstat()),"cut not completed")
            exchange(peer,{"held":nonce})
        return receipt


def listen(args,p,work):
    # The source owner creates this one-shot endpoint in its own non-writable
    # directory. A different coordinator UID needs traversable parent(s) and group access.
    path=args.socket
    parent=path.parent.lstat()
    require(path.is_absolute() and stat.S_ISDIR(parent.st_mode) and parent.st_uid==os.geteuid()
            and not parent.st_mode & 0o022 and not path.exists(),"invalid custody socket")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        try:
            path.chmod(0o600)
            if args.socket_group is not None:
                os.chown(path,-1,args.socket_group)
                path.chmod(0o660)
            listener.listen(1)
            listener.settimeout(args.timeout)
            channel,_=listener.accept()
            with channel:
                channel.settimeout(args.timeout)
                require(peer_uid(channel)==args.coordinator_uid,"unexpected recovery coordinator")
                msg=receive(channel)
                require(set(msg)=={"cut","nonce","profile_sha256"} and msg["cut"]==p["cut"] and
                        msg["profile_sha256"]==args.profile_sha256 and HEX.fullmatch(msg["nonce"]),"unexpected cut")
                return frozen_capture(args,p,work,channel,msg["nonce"])
        finally:
            path.unlink(missing_ok=True)


def stage(args,p,work):
    require((args.cut_receipt is None)==(args.cut_sha256 is None),"missing cohort receipt")
    if args.cut_receipt is not None:
        cut=pinned(args.cut_receipt,args.cut_sha256)
        require(cut["contract"]=="writ-separated-owner-cut-receipt/1" and cut["cut"]==p["cut"] and
                cut["owners"][p["name"]]=={"name":p["name"],"profile_sha256":args.profile_sha256,
                "archive_sha256":args.archive_sha256},"member belongs to a different cohort")
    checked_file(args.archive,p["max_bytes"]+65536)
    checked_file(args.key,65536)
    sealed=work/"sealed"
    with args.archive.open("rb") as left,sealed.open("xb") as right:
        copy_bounded(left,right,p["max_bytes"]+65536)
    require(digest(sealed)==args.archive_sha256,"archive differs")
    archive=work/"owner.zip"
    cert=prepared_recipient(args,work,p)
    openssl(["-decrypt","-binary","-inform","DER","-in",sealed,"-recip",cert,"-inkey",args.key,"-out",archive])
    with ZipFile(archive) as zipped:
        entries=zipped.infolist()
        require([v.filename for v in entries]==["profile.sha256","owner.sqlite"] and
                all(v.compress_type==ZIP_STORED for v in entries) and entries[0].file_size==64 and
                zipped.read(entries[0])==args.profile_sha256.encode() and 0<entries[1].file_size<=p["max_bytes"],
                "invalid member image")
        source=work/"owner.sqlite"
        with zipped.open(entries[1]) as left,source.open("xb") as right:
            copy_bounded(left,right,p["max_bytes"])
    with closing(sqlite3.connect(source.as_uri()+"?immutable=1",uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        verify(db,p)
    # Publish a neutral container. It cannot be opened as any live credential,
    # custody, project disposition, configuration or contract authority.
    private_dir(args.destination.parent)
    if args.destination.exists():
        checked_file(args.destination,p["max_bytes"]+65536)
        require(digest(args.destination)==digest(archive),"stage differs")
    else:
        publish(archive,args.destination,p["max_bytes"]+65536)
    return {"name":p["name"],"archive_sha256":args.archive_sha256,"logical_sha256":p["logical_sha256"]}


def coordinate(args,work):
    plan=pinned(args.profile,args.profile_sha256)
    require(set(plan)=={"contract","primary_kind","primary_profile_sha256","cut","owners"} and
            plan["contract"]=="writ-separated-owner-cut/1" and plan["primary_kind"] in PRIMARY and
            HEX.fullmatch(plan["cut"]) and HEX.fullmatch(plan["primary_profile_sha256"]) and
            isinstance(plan["owners"],list) and plan["owners"],"invalid common cut")
    private_dir(args.destination.parent)
    require(not args.destination.exists() and args.primary_args[:1]==["--"] and
            args.primary_args.count("--profile-sha256")==1 and
            args.primary_args[args.primary_args.index("--profile-sha256")+1]==plan["primary_profile_sha256"],
            "primary recovery profile differs")
    nonce=secrets.token_hex(32)
    with ExitStack() as stack:
        connections=[]
        receipts={}
        for owner in plan["owners"]:
            require(set(owner)=={"name","uid","socket","profile_sha256"} and NAME.fullmatch(owner["name"]) and
                    HEX.fullmatch(owner["profile_sha256"]) and type(owner["uid"]) is int and owner["uid"]>=0 and
                    owner["name"] not in receipts,"invalid participant")
            path=Path(owner["socket"])
            info=path.lstat()
            require(path.is_absolute() and stat.S_ISSOCK(info.st_mode) and info.st_uid==owner["uid"] and
                    not info.st_mode & 0o007, "unknown owner endpoint")
            chan=stack.enter_context(socket.socket(socket.AF_UNIX,socket.SOCK_STREAM))
            chan.settimeout(args.timeout)
            chan.connect(str(path))
            require(peer_uid(chan)==owner["uid"],"wrong source owner")
            exchange(chan,{"cut":plan["cut"],"profile_sha256":owner["profile_sha256"],"nonce":nonce})
            answer=receive(chan)
            frozen=answer["frozen"]
            require(answer["nonce"]==nonce and set(frozen)=={"name","profile_sha256","archive_sha256"} and
                    frozen["name"]==owner["name"] and frozen["profile_sha256"]==owner["profile_sha256"] and
                    HEX.fullmatch(frozen["archive_sha256"]), "invalid frozen owner receipt")
            receipts[owner["name"]]=frozen
            connections.append(chan)
        reply=subprocess.run([sys.executable,"-E","-s","-S","-B",ROOT/PRIMARY[plan["primary_kind"]],"capture",*args.primary_args[1:]],
                             capture_output=True,timeout=args.timeout,check=True)
        primary=json.loads(reply.stdout,object_pairs_hook=unique_fields)
        require(primary["profile_sha256"]==plan["primary_profile_sha256"] and HEX.fullmatch(primary["archive_sha256"]),
                "invalid primary capture")
        for chan in connections:
            exchange(chan,{"finish":nonce})
            require(receive(chan)=={"held":nonce},"source fence lost")
        receipt={"contract":"writ-separated-owner-cut-receipt/1","cut":plan["cut"],
                 "profile_sha256":args.profile_sha256,"primary":primary,"owners":receipts}
        record=work/"cut.json"
        record.write_bytes(json.dumps(receipt,sort_keys=True,separators=(",",":")).encode()+b"\n")
        publish(record,args.destination,65536)
        return {"cut_sha256":digest(record),"profiles":len(receipts)+1}


def main():
    cmd=argparse.ArgumentParser(description=__doc__)
    subs=cmd.add_subparsers(dest="mode",required=True)
    for mode in ("capture","stage","coordinate"):
        sub=subs.add_parser(mode)
        for name in ("profile","scratch","destination"):
            sub.add_argument("--"+name,type=Path,required=True)
        sub.add_argument("--profile-sha256",required=True)
        if mode!="stage":
            sub.add_argument("--timeout",required=True,type=float)
        if mode=="coordinate":
            sub.add_argument("primary_args",nargs=argparse.REMAINDER)
        else:
            sub.add_argument("--recipient",required=True,type=Path)
        if mode=="capture":
            sub.add_argument("--database",required=True,type=Path)
            sub.add_argument("--socket",type=Path)
            sub.add_argument("--socket-group",type=int)
            sub.add_argument("--coordinator-uid",type=int)
        if mode=="stage":
            sub.add_argument("--cut-receipt",type=Path)
            sub.add_argument("--cut-sha256")
            sub.add_argument("--archive",required=True,type=Path)
            sub.add_argument("--archive-sha256",required=True)
            sub.add_argument("--key",required=True,type=Path)
    args=cmd.parse_args()
    try:
        private_dir(args.scratch)
        with TemporaryDirectory(dir=args.scratch) as tmp:
            work=Path(tmp)
            if args.mode=="coordinate":
                report=coordinate(args,work)
            else:
                p=profile(args)
                if args.mode=="stage":
                    report=stage(args,p,work)
                else:
                    require((args.socket is None)==(args.coordinator_uid is None),"missing coordinator binding")
                    report=listen(args,p,work) if args.socket else frozen_capture(args,p,work)
        print(json.dumps(report,sort_keys=True))
    except (BadZipFile,EOFError,OSError,ValueError,TypeError,IndexError,KeyError,sqlite3.Error,subprocess.SubprocessError):
        cmd.exit(1,"separate owner recovery unavailable\n")


if __name__=="__main__":
    main()
