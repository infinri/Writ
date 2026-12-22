"""Promote a verified physical copy of the completed, disposable Writ TLS fixture."""

from contextlib import closing
import json
import os
from pathlib import Path
from select import select
import socket
import subprocess
import sys
import time


def call(argv, *, env=None, ok=True):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=60, env=env)
    if ok and result.returncode:
        raise RuntimeError(result.stderr[-800:])
    return result


def checked(test, message):
    if not test:
        raise RuntimeError(message)


def until(probe):
    end = time.monotonic() + 30
    while not probe():
        checked(time.monotonic() < end, "replication wait expired")
        time.sleep(0.1)


fixture, pg_bin, source_port = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
primary = fixture / "data"
replica = fixture / "standby"
socket_dir = fixture / "socket"
standby_socket = fixture / "standby-sockets"
standby_socket.mkdir(mode=0o700)
primary_log = fixture / "server.log"
standby_log = fixture / "standby.log"
pg = lambda name: str(pg_bin / name)
checked(fixture.name.startswith("writ-m10-tls.") and primary_log.is_file() and not replica.exists(),
        "requires a fresh disposable integration fixture")
with closing(socket.socket()) as sock:
    sock.bind(("127.0.0.1", 0))
    standby_port = str(sock.getsockname()[1])
opts = f"-p {standby_port} -k {standby_socket} -c listen_addresses=localhost"
sql_base = [pg("psql"), "-XqAtw", "-v", "ON_ERROR_STOP=1"]


def owner(stmt, *, standby=False, database="postgres"):
    address = standby_socket if standby else socket_dir
    port = standby_port if standby else source_port
    return call([*sql_base, "-h", address, "-p", port, "-U", "fixture_owner", "-d", database, "-c", stmt]).stdout.strip()


def worker_env(port):
    return {**os.environ, "PGHOST": "localhost", "PGPORT": port, "PGUSER": "fixture_worker",
            "PGDATABASE": "postgres", "PGSSLMODE": "verify-full", "PGSSLROOTCERT": str(fixture / "ca.pem"),
            "PGCONNECT_TIMEOUT": "2"}


def append(code, epoch=2):
    return f"""SELECT coalesce(writ_ledger.append_audit('integration','worker',repeat('a',64),
                repeat('b',64),{epoch},'refusal','{code}',NULL,NULL,NULL,NULL),0)"""


def durable(standby=False):
    # Grant-free and M4-backed effects share the sink. Preserve the outstanding
    # reservation whose approver was withdrawn and the unknown legacy outcome.
    found = owner("""SELECT json_build_array(r.tenant,r.project,r.idempotency_key,r.fingerprint,
                     r.status,r.permit,q.outstanding) FROM writ_ledger.execution_receipt r
                     JOIN writ_ledger.tenant_quota q USING(tenant)
                     WHERE (r.tenant,r.idempotency_key) IN (('fixture-tenant','quota-three'),
                     ('fixture-tenant','declined-target'),('fixture-tenant','m4-approved'),
                     ('fixture-tenant','m4-race'),('reconcile-race','first'))
                     ORDER BY r.tenant,r.idempotency_key""", standby=standby)
    receipts = [json.loads(row) for row in found.splitlines()]
    checked(len(receipts) == 5 and {r[4] for r in receipts} ==
            {"observed_success", "observed_failure", "unknown_reconcile", "reserved"}, "unexpected broker outcomes")
    target = owner("""SELECT json_build_array(p.idempotency_key,p.permit,p.fingerprint,p.outcome,
                     (SELECT count(*) FROM writ_effect_target.changed c WHERE c.permit=p.permit))
                     FROM writ_effect_sink.permit p WHERE p.tenant='fixture-tenant' AND p.idempotency_key IN
                     ('quota-three','declined-target','m4-approved') ORDER BY p.idempotency_key""",
                   standby=standby, database="fixture_effect")
    sinks = [json.loads(row) for row in target.splitlines()]
    checked([row[3:] for row in sinks] == [["failed", 0], ["applied", 1], ["applied", 1]],
            "unexpected independent target accounting")
    for key, permit, fingerprint, outcome, _ in sinks:
        checked(any(r[2] == key and r[3] == fingerprint and r[5] == permit and
                    r[4] == ("observed_success" if outcome == "applied" else "observed_failure")
                    for r in receipts), "ledger and target bindings differ")
    grants = owner("""SELECT json_build_array(r.idempotency_key,r.status,r.permit,u.grant_label,
                     a.binding,a.challenge_id,a.request_fingerprint,a.revoked)
                     FROM writ_ledger.execution_receipt r JOIN writ_ledger.m4_grant_use u
                     USING (tenant,project,idempotency_key,grant_label)
                     JOIN LATERAL writ_ledger.current_m4_grant(r.tenant,r.project,r.grant_label) a
                     ON a.request_fingerprint=r.fingerprint WHERE r.tenant='fixture-tenant'
                     AND r.idempotency_key IN ('m4-approved','m4-race') ORDER BY r.idempotency_key""",
                   standby=standby)
    lineage = [json.loads(row) for row in grants.splitlines()]
    checked(len(lineage) == 2 and [row[1] for row in lineage] == ["observed_success", "reserved"]
            and lineage[0][2] is not None and lineage[1][2] is None and all(row[7] for row in lineage),
            "M4 grant use, permit, withdrawal or decision lineage lost")
    return receipts, sinks, lineage


before = durable()
conn = f"host={socket_dir} port={source_port} user=fixture_owner application_name=writ_physical_standby"
call([pg("pg_basebackup"), "-D", replica, "-d", conn, "-R", "-X", "stream",
      "--checkpoint=fast", "--manifest-checksums=SHA256"])
# Lose one required file in the new physical image. The primary and its
# immutable source inputs are untouched, and the manifest must reject it.
control = replica / "global/pg_control"
saved = fixture / "held-control"
control.rename(saved)
try:
    checked(call([pg("pg_verifybackup"), replica], ok=False).returncode != 0, "incomplete backup accepted")
    checked(call([pg("pg_ctl"), "-D", replica, "-l", standby_log, "-o", opts, "-w", "start"],
                 ok=False).returncode != 0, "incomplete standby started")
finally:
    saved.rename(control)
call([pg("pg_verifybackup"), replica])
call([pg("pg_ctl"), "-D", replica, "-l", standby_log, "-o", opts, "-w", "start"])
try:
    until(lambda: owner("SELECT count(*) FROM pg_stat_replication WHERE application_name='writ_physical_standby' "
                        "AND state='streaming'") == "1")
    checked(owner("SELECT pg_is_in_recovery()", standby=True) == "t", "not a physical standby")
    owner("ALTER SYSTEM SET synchronous_standby_names='writ_physical_standby'")
    owner("SELECT pg_reload_conf()")
    until(lambda: owner("SELECT sync_state FROM pg_stat_replication WHERE application_name='writ_physical_standby'") == "sync")
    epoch = call([*sql_base, "-c", "SET synchronous_commit='remote_apply';" +
                  append("PHYSICAL_COMMITTED")], env=worker_env(source_port)).stdout.strip()
    checked(epoch == "2", "source worker did not commit at its epoch")
    committed = owner("SELECT sequence FROM writ_ledger.audit_event WHERE code='PHYSICAL_COMMITTED'")
    checked(committed.isdecimal(), "missing source audit commitment")
    # The current source is disconnected while a different authenticated
    # worker has an uncommitted governed mutation on its real TLS connection.
    with subprocess.Popen(sql_base, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, env=worker_env(source_port)) as client:
        client.stdin.write("BEGIN;\n" + append("PHYSICAL_UNCOMMITTED") + ";\n")
        client.stdin.flush()
        ready, _, _ = select([client.stdout], [], [], 10)
        checked(ready and client.stdout.readline().strip() == "2", "transaction did not reach primary")
        start = time.monotonic_ns()
        call([pg("pg_ctl"), "-D", primary, "-m", "immediate", "-w", "stop"])
        primary.rename(fixture / "lost-primary")
        try:
            client.stdin.write("COMMIT;\n")
            client.stdin.flush()
        except BrokenPipeError:
            pass
        client.stdin.close()
        checked(client.wait(timeout=10) != 0, "old TLS session accepted a commit after primary loss")
    checked(call([*sql_base, "-c", "SELECT 1"], env=worker_env(source_port), ok=False).returncode != 0,
            "unavailable old endpoint accepted a connection")
    call([pg("pg_ctl"), "-D", replica, "-w", "promote"])
    checked(owner("SELECT pg_is_in_recovery()", standby=True) == "f", "standby still in recovery")
    checked(owner("SELECT sequence||':'||code FROM writ_ledger.audit_event WHERE code LIKE 'PHYSICAL_%'",
                  standby=True) == committed + ":PHYSICAL_COMMITTED", "commit boundary changed")
    sink_env = {**worker_env(standby_port), "PGDATABASE": "fixture_effect"}
    for key, permit, fingerprint, outcome, _ in before[1]:
        # These exact keys and outcomes were read from the original primary.
        checked(key in ("quota-three", "declined-target", "m4-approved") and isinstance(permit, int), "unexpected source binding")
        checked(fingerprint.startswith("sha256:") and len(fingerprint) == 71 and
                all(c in "0123456789abcdef" for c in fingerprint[7:]), "invalid content fingerprint")
        bound = "'fixture-tenant','fixture-project',repeat('a',64),repeat('b',64),1"
        sink = "'independent-test-sink'"
        observed = call([*sql_base, "-c", f"SELECT idempotency_key,fingerprint,outcome FROM "
                         f"writ_effect_sink.read_outcome({bound},{sink},{permit})"], env=sink_env).stdout.strip()
        checked(observed == "|".join((key, fingerprint, outcome)), "fresh adapter failed to recover exact outcome")
        repeated = call([*sql_base, "-c", f"SELECT writ_effect_sink.claim_bound({bound},{permit},"
                         f"'{key}','{fingerprint}',{sink})"], env=sink_env)
        checked(repeated.stdout.strip() == "f", "promoted sink reclaimed a consumed permit")
    checked(durable(standby=True) == before, "takeover or retry changed quota, permit or effect")
    stale = call([*sql_base, "-c", append("PHYSICAL_STALE", 1)], env=worker_env(standby_port))
    checked(stale.stdout.strip() == "2", "stale logical writer failed to discover current epoch")
    current = call([*sql_base, "-c", append("PHYSICAL_SUCCESSOR")], env=worker_env(standby_port))
    successor = owner("SELECT sequence FROM writ_ledger.audit_event WHERE code='PHYSICAL_SUCCESSOR'", standby=True)
    checked(current.stdout.strip() == "2" and successor.isdecimal() and int(successor) > int(committed),
            "current logical writer unavailable")
    checked(owner("SELECT count(*) FROM writ_ledger.audit_event WHERE code='PHYSICAL_STALE'",
                  standby=True) == "0", "stale writer created evidence")
    print(json.dumps({"physical_backup": "verified", "damaged_copy": "refused", "synchronous_apply": True,
                      "original_primary": "offline", "fresh_tls_worker": "verified",
                      "loss_to_checked_successor_ms": round((time.monotonic_ns()-start)/1e6, 2),
                      "committed_effects": 2, "m4_grant_uses": len(before[2]), "unresolved_receipt": "unknown_reconcile"}))
finally:
    call([pg("pg_ctl"), "-D", replica, "-m", "fast", "-w", "stop"])
