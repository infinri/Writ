"""Capture an encrypted native PostgreSQL ledger, independent sink and stopped Neo4j cohort."""

import argparse
from contextlib import ExitStack, contextmanager
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import stat
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "m12/migration-fixtures"))
from recover_local_stores import checked_file, copy_bounded, digest, openssl, require, sync
from migration_plan import unique_fields

SCHEMAS = {"ledger": ("writ_migration", "writ_ledger"), "sink": ("writ_effect_sink",)}
MEMBERS = ("ledger.dump", "sink.dump", "graph.dump")
PG_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}")


def psql(service, *args):
    require(PG_NAME.fullmatch(service), "invalid PostgreSQL service")
    return ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", "service="+service, *args]


@contextmanager
def frozen_database(service, role):
    schemas = ",".join("'"+s+"'" for s in SCHEMAS[role])
    # Check the actual relation locks as well as the frozen table set. Concurrent
    # addition or replacement of a governed table makes this capture unavailable.
    admitted = f"""SELECT coalesce(bool_and(EXISTS(SELECT FROM pg_locks l
             WHERE l.pid=pg_backend_pid() AND l.relation=c.oid AND l.granted AND l.mode='ShareLock')),false)
         FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
         WHERE n.nspname IN ({schemas}) AND c.relkind IN ('r','p')"""
    statement = f"""
        BEGIN ISOLATION LEVEL READ COMMITTED;
        SELECT format('LOCK TABLE %I.%I IN SHARE MODE NOWAIT',schemaname,tablename)
          FROM pg_catalog.pg_tables WHERE schemaname IN ({schemas}) ORDER BY schemaname,tablename
        \\gexec
        SELECT pg_export_snapshot() WHERE ({admitted});
        \\echo ready
    """
    with subprocess.Popen(psql(service), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as db:
        try:
            db.stdin.write(statement)
            db.stdin.flush()
            snapshot = db.stdout.readline().strip()
            require(re.fullmatch(r"[a-fA-F0-9-]+",snapshot) and db.stdout.readline().strip()=="ready",
                    "could not freeze PostgreSQL source")
            yield snapshot
            db.stdin.write(f"SELECT CASE WHEN ({admitted}) THEN 'still-frozen' ELSE 'changed' END;\n")
            db.stdin.flush()
            require(db.stdout.readline().strip()=="still-frozen", "PostgreSQL freeze lost")
        finally:
            db.stdin.close()
            db.wait()
        require(db.returncode == 0, "PostgreSQL freeze failed")


def query(service, query_text):
    return subprocess.check_output(psql(service,"-c",query_text), text=True).strip()


def identity(service, role, *, include_oid=False):
    table = "writ_migration.writer_admission" if role=="ledger" else "writ_effect_sink.scope"
    extra = ",admitted_epoch" if role=="ledger" else ",sink_id"
    if include_oid:
        extra += ",(SELECT oid::bigint FROM pg_database WHERE datname=current_database())"
    output = query(service, f"""SELECT json_build_array(current_database(),(SELECT system_identifier::text
        FROM pg_control_system()),tenant,project,source_digest,staged_digest,epoch{extra}) FROM {table}""")
    rows = output.splitlines()
    require(len(rows)==1, "configured native profile requires a dedicated single-scope database")
    return json.loads(rows[0])


def check_accounting(services):
    # Metadata only. Read the two already frozen stores in the same total permit
    # order. A missing observation remains unknown; it is never made a success.
    query_text = {
        "ledger": """SELECT permit,tenant,project,idempotency_key,fingerprint,status FROM writ_ledger.execution_receipt
                     WHERE permit IS NOT NULL ORDER BY permit""",
        "sink": """SELECT p.permit,p.tenant,p.project,p.idempotency_key,p.fingerprint,p.outcome
                   FROM writ_effect_sink.permit p ORDER BY p.permit""",
    }
    inconsistent = query(services["sink"], """SELECT count(*) FROM writ_effect_sink.permit p WHERE NOT EXISTS(
        SELECT FROM writ_effect_sink.dispatch_binding b WHERE (b.tenant,b.project,b.epoch,b.permit,b.fingerprint,b.idempotency_key)
        =(p.tenant,p.project,p.epoch,p.permit,p.fingerprint,p.idempotency_key))""")
    require(inconsistent == "0", "sink outcome without matching dispatch authority")
    query_text["sink"] = """SELECT b.permit,b.tenant,b.project,b.idempotency_key,b.fingerprint,p.outcome
        FROM writ_effect_sink.dispatch_binding b LEFT JOIN writ_effect_sink.permit p USING(tenant,permit)
        ORDER BY b.permit"""
    with ExitStack() as reports:
        children = {}
        streams = {}
        for role in SCHEMAS:
            cmd = psql(services[role],"-c",f"COPY ({query_text[role]}) TO STDOUT WITH CSV")
            proc = reports.enter_context(subprocess.Popen(cmd, stdout=subprocess.PIPE,text=True))
            reports.callback(proc.stdout.close)
            children[role] = proc
            streams[role] = csv.reader(proc.stdout)
        effect = next(streams["sink"],None)
        for row in streams["ledger"]:
            terminal = {"observed_success":"applied","observed_failure":"failed"}.get(row[-1])
            if effect is None or int(effect[0])>int(row[0]):
                require(terminal is None,"terminal receipt without sink outcome")
                continue
            require(row[:-1]==effect[:-1] and row[-1]!="reserved" and
                    (terminal is None or terminal==effect[-1]),"receipt differs from independent sink")
            effect=next(streams["sink"],None)
        require(effect is None,"unbound effect at capture")
        require(all(child.wait()==0 for child in children.values()),"PostgreSQL accounting unavailable")


def store_commitment(path):
    """Bind the native graph record and index files independently of its logical name."""
    head = hashlib.sha256(b"writ-native-neo4j-store/1\n")
    for base, directories, names in os.walk(path):
        directories.sort()
        for sub in directories:
            require(not (Path(base)/sub).is_symlink(), "unexpected graph directory link")
        for entry in sorted(names):
            item = Path(base)/entry
            local = str(item.relative_to(path))
            if local == "database_lock":
                continue
            require(stat.S_ISREG(item.lstat().st_mode), "unexpected graph file type")
            head.update(json.dumps([local,digest(item)],ensure_ascii=True,separators=(",",":")).encode()+b"\n")
    return head.hexdigest()


def pg_commitment(service, role):
    """Bind the frozen native tables, including audit history, across database recovery."""
    schemas = ",".join("'"+s+"'" for s in SCHEMAS[role])
    relations = query(service, f"""SELECT schemaname||'.'||tablename FROM pg_tables
        WHERE schemaname IN ({schemas}) ORDER BY schemaname COLLATE "C",tablename COLLATE "C" """).splitlines()
    require(relations, "missing native schemas")
    head = hashlib.sha256(("writ-native-postgres-rows/1:"+role+"\n").encode())
    for table in relations:
        require(re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*",table),"unrecognized recovery relation")
        head.update((table+"\n").encode())
        stmt = f"""SET timezone='UTC'; SET bytea_output='hex'; SET datestyle='ISO,YMD';
            COPY (SELECT encode(sha256(convert_to(to_jsonb(item)::text,'UTF8')),'hex') COLLATE "C"
                  FROM {table} item ORDER BY 1) TO STDOUT;"""
        # Only fixed-width row commitments leave the server. Native pg_dump handles
        # the original bytes, ownership, sequences and ACLs on its own snapshot.
        with subprocess.Popen(psql(service,"-c",stmt), stdout=subprocess.PIPE) as pipe:
            for row in pipe.stdout:
                require(re.fullmatch(rb"[0-9a-f]{64}\n",row), "invalid native row commitment")
                head.update(row)
            require(pipe.wait()==0, "PostgreSQL commitment unavailable")
    return head.hexdigest()


def pg_schema_commitment(service, role, snapshot=None):
    """Hash the native schema, including routine definitions, owners and ACLs."""
    require(PG_NAME.fullmatch(service), "invalid PostgreSQL service")
    # Only the digest leaves this process. Fix pg_dump's random psql guard
    # for reproducibility. The emitted script is never saved or executed.
    args = ["pg_dump", "--schema-only", "--restrict-key=WritRecoverySchemaDigest2",
            "-d", "service="+service, *["--schema="+name for name in SCHEMAS[role]]]
    if snapshot is not None:
        args.append("--snapshot="+snapshot)
    with subprocess.Popen(args, stdout=subprocess.PIPE) as proc:
        commitment = hashlib.file_digest(proc.stdout, "sha256").hexdigest()
        require(proc.wait() == 0, "PostgreSQL schema commitment unavailable")
    return commitment


def graph_identity(args, profile, work):
    name = profile["graph_name"]
    config = work/"neo4j.conf"
    data = args.graph_data.resolve(strict=True)
    logs = args.graph_transactions.resolve(strict=True)
    require(all(not any(c in str(path) for c in "\r\n\\") for path in (data,logs)), "invalid graph location")
    config.write_text(f"server.directories.data={data}\nserver.directories.transaction.logs.root={logs}\n")
    fixed = [args.neo4j_admin, "database"]
    opts = ["--additional-config="+str(config)]
    raw = subprocess.check_output([*fixed,"info",*opts,"--format=json",name])
    record = json.loads(raw)
    require(record.get("databaseName")==name and record.get("inUse")=="false"
            and record.get("recoveryRequired")=="false", "graph owner is active or requires recovery")
    root = data/"databases"/name
    require(root.is_dir() and not root.is_symlink() and store_commitment(root)==profile["graph_store_sha256"] and
            record["lastCommittedTransaction"]==str(profile["graph_transaction"]), "graph identity differs")
    return fixed, opts


def profile_input(args):
    checked_file(args.profile, 16384)
    raw = args.profile.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==args.profile_sha256,"wrong recovery profile")
    value=json.loads(raw, object_pairs_hook=unique_fields)
    fields={"contract","generation","recipient_sha256","max_bytes","ledger","sink","graph_name",
            "graph_store_sha256","graph_transaction","ledger_rows_sha256","sink_rows_sha256"}
    include_oid = value["contract"] == "writ-native-pg-neo4j-recovery/2"
    pins = ["graph_store_sha256","ledger_rows_sha256","sink_rows_sha256","recipient_sha256"]
    if include_oid:
        schema_pins = ["ledger_schema_sha256", "sink_schema_sha256"]
        fields.update(schema_pins)
        pins.extend(schema_pins)
    require(set(value)==fields and value["contract"] in ("writ-native-pg-neo4j-recovery/1","writ-native-pg-neo4j-recovery/2")
            and type(value["generation"]) is int and value["generation"]>0
            and type(value["max_bytes"]) is int and 0<value["max_bytes"]<2**63-65536
            and type(value["graph_transaction"]) is int and value["graph_transaction"]>=0
            and re.fullmatch(r"[a-z][a-z0-9.-]{0,62}",value["graph_name"]) and value["graph_name"] not in ("ledger","sink","system")
            and all(re.fullmatch(r"[a-f0-9]{64}",value[key]) for key in pins),
            "invalid native recovery profile")
    ledger,sink=value["ledger"],value["sink"]
    require(type(ledger) is list and type(sink) is list and len(ledger)==len(sink)==(9 if include_oid else 8) and
            ledger[:2]!=sink[:2] and ledger[2:7]==sink[2:7]
            and all(type(x) is str and x for x in [*ledger[:6],*sink[:6],sink[7]])
            and all(type(epoch) is int for epoch in (ledger[6], sink[6], ledger[7]))
            and 1 <= ledger[7] <= ledger[6], "invalid independent scope/epoch binding")
    if include_oid:
        require(all(type(row[8]) is int and 0 < row[8] < 2**32 for row in (ledger, sink))
                and (ledger[1], ledger[8]) != (sink[1], sink[8]), "invalid database identity")
    return value


def capture(args,p,work,cert):
    services={"ledger":args.ledger_service,"sink":args.sink_service}
    with ExitStack() as fence:
        snapshots={k:fence.enter_context(frozen_database(v,k)) for k,v in services.items()}
        require(all(identity(services[k],k,include_oid=len(p[k])==9)==p[k] for k in SCHEMAS),"native PostgreSQL identity differs")
        check_accounting(services)
        require(all(pg_commitment(services[k],k)==p[k+"_rows_sha256"] for k in SCHEMAS),
                "native rows differ from independently retained commitments")
        if "ledger_schema_sha256" in p:
            require(all(pg_schema_commitment(services[k],k,snapshots[k])==p[k+"_schema_sha256"] for k in SCHEMAS),
                    "native schema differs from independently retained commitment")
        for k,schemas in SCHEMAS.items():
            subprocess.run(["pg_dump","-d","service="+services[k],"--snapshot="+snapshots[k],"-Fc",
                            *["--schema="+name for name in schemas],"-f",work/(k+".dump")],check=True)
        command, opts=graph_identity(args,p,work)
        subprocess.run([*command,"dump",*opts,"--to-path="+str(work),p["graph_name"]],check=True,
                       stdout=subprocess.DEVNULL)
        (work/(p["graph_name"]+".dump")).rename(work/"graph.dump")
        graph_identity(args,p,work)
    require(sum((work/n).stat().st_size for n in MEMBERS)<=p["max_bytes"],"cohort exceeds budget")
    plain=work/"cohort.zip"
    with ZipFile(plain,"x",compression=ZIP_STORED) as archive:
        archive.writestr("profile.sha256",args.profile_sha256)
        for name in MEMBERS:
            archive.write(work/name,name)
    with TemporaryDirectory(dir=args.destination.parent) as publication:
        ciphertext=Path(publication)/"ciphertext"
        openssl(["-encrypt","-binary","-aes-256-gcm","-outform","DER","-in",plain,"-out",ciphertext,
                 "-recip",cert,"-keyopt","rsa_padding_mode:oaep","-keyopt","rsa_oaep_md:sha256"])
        ciphertext.chmod(0o600)
        sync(ciphertext)
        os.link(ciphertext,args.destination)
        sync(args.destination.parent)
        return digest(ciphertext)


def verify_restored(args, profile, work):
    services = {"ledger": args.ledger_service, "sink": args.sink_service}
    include_oid = len(profile["ledger"]) == 9
    used_names = {tuple(profile[role][:2]) for role in SCHEMAS}
    used_oids = {(profile[role][1], profile[role][8]) for role in SCHEMAS} if include_oid else set()
    with ExitStack() as fence:
        for role, service in services.items():
            snapshot = fence.enter_context(frozen_database(service, role))
            target = identity(service, role, include_oid=True)
            database = tuple(target[:2])
            object_id = (target[1], target[8])
            require(database not in used_names and object_id not in used_oids
                    and target[2:8] == profile[role][2:8],
                    "expected an independent restored database with the original scope bindings")
            used_names.add(database)
            used_oids.add(object_id)
            if include_oid:
                require(pg_schema_commitment(service, role, snapshot) == profile[role+"_schema_sha256"],
                        "restored PostgreSQL schema differs")
            require(pg_commitment(service, role) == profile[role+"_rows_sha256"],
                    "restored PostgreSQL data differs")
        check_accounting(services)
        graph_identity(args, profile, work)


def stage(args,p,work,cert):
    checked_file(args.archive,p["max_bytes"]+65536)
    checked_file(args.key,65536)
    sealed=work/"ciphertext"
    with args.archive.open("rb") as src, sealed.open("xb") as out:
        copy_bounded(src,out,p["max_bytes"]+65536)
    require(digest(sealed)==args.archive_sha256,"wrong archive")
    plain=work/"cohort.zip"
    openssl(["-decrypt","-binary","-inform","DER","-in",sealed,"-inkey",args.key,"-recip",cert,"-out",plain])
    with TemporaryDirectory(dir=args.destination.parent) as publication, ZipFile(plain) as archive:
        stage_dir=Path(publication)/"stage"
        stage_dir.mkdir(mode=0o700)
        entries=archive.infolist()
        require([e.filename for e in entries]==["profile.sha256",*MEMBERS] and entries[0].file_size==64
                and all(e.compress_type==ZIP_STORED for e in entries)
                and sum(e.file_size for e in entries[1:])<=p["max_bytes"]
                and archive.read(entries[0])==args.profile_sha256.encode(),"wrong native members")
        for entry in entries[1:]:
            name=p["graph_name"]+".dump" if entry.filename=="graph.dump" else entry.filename
            path=stage_dir/name
            with archive.open(entry) as src,path.open("xb") as out:
                copy_bounded(src,out,entry.file_size)
            path.chmod(0o600)
            sync(path)
            if entry.filename!="graph.dump":
                subprocess.run(["pg_restore","--list",path],stdout=subprocess.DEVNULL,check=True)
        sync(stage_dir)
        if args.destination.exists():
            require(args.destination.is_dir() and not args.destination.is_symlink()
                    and set(x.name for x in args.destination.iterdir())==set(x.name for x in stage_dir.iterdir()),
                    "conflicting stage")
            for x in stage_dir.iterdir():
                checked_file(args.destination/x.name,p["max_bytes"])
                require(digest(args.destination/x.name)==digest(x),"stage differs")
        else:
            stage_dir.rename(args.destination)
        sync(args.destination.parent)
    return args.archive_sha256


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="mode",required=True)
    for mode in ("capture","stage","verify-restored"):
        cmd=commands.add_parser(mode)
        for name in (("profile","scratch") if mode=="verify-restored" else ("profile","recipient","scratch","destination")):
            cmd.add_argument("--"+name,required=True,type=Path)
        cmd.add_argument("--profile-sha256",required=True)
        if mode!="stage":
            for name in ("ledger-service","sink-service"):
                cmd.add_argument("--"+name,required=True)
            for name in ("neo4j-admin","graph-data","graph-transactions"):
                cmd.add_argument("--"+name,required=True,type=Path)
        else:
            cmd.add_argument("--archive",required=True,type=Path)
            cmd.add_argument("--archive-sha256",required=True)
            cmd.add_argument("--key",required=True,type=Path)
    args=parser.parse_args()
    try:
        p=profile_input(args)
        for directory in ((args.scratch,) if args.mode=="verify-restored" else (args.scratch,args.destination.parent)):
            metadata=directory.lstat()
            require(directory.is_dir() and not directory.is_symlink() and metadata.st_uid==os.geteuid()
                    and not metadata.st_mode & 0o077,"private operator directory required")
        with TemporaryDirectory(dir=args.scratch) as temporary:
            work=Path(temporary)
            if args.mode == "verify-restored":
                verify_restored(args, p, work)
                print(json.dumps({"profile_sha256": args.profile_sha256, "status": "verified native stores"}))
                return
            checked_file(args.recipient,65536,private=False)
            cert=work/"recipient.pem"
            cert.write_bytes(args.recipient.read_bytes())
            require(digest(cert)==p["recipient_sha256"],"wrong recipient")
            result=(capture if args.mode=="capture" else stage)(args,p,work,cert)
        print(json.dumps({"profile_sha256":args.profile_sha256,"archive_sha256":result}))
    except (OSError,ValueError,KeyError,TypeError,subprocess.CalledProcessError,BadZipFile):
        parser.exit(1,"native recovery unavailable\n")


if __name__=="__main__":
    main()
