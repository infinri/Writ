"""Construct a single verified, scoped historical inventory from pinned SQLite projections."""
import hashlib
import json
import re
import tarfile
import tempfile

from convert_receipts import unique_object
from load_sqlite_archive import digest, json_bytes, private_snapshot, require, sql_check


def prepare_set(plan_path, plan_pin, packages, directory, tenant, project):
    from install_history import LIMIT, prepare

    with tempfile.TemporaryFile(dir=directory) as frozen:
        private_snapshot(plan_path, frozen, plan_pin, max_bytes=65536)
        plan = json.load(frozen, object_pairs_hook=unique_object)
    require(set(plan) == {"contract", "tenant", "project", "sources"}
            and plan["contract"] == "writ-historical-source-set/1"
            and (tenant, project) == (plan["tenant"], plan["project"])
            and isinstance(plan["sources"], list) and 2 <= len(plan["sources"]) <= 64,
            "invalid historical source set")
    sources, stages = [], []
    ledgers = set()
    sql = ["CREATE TEMP TABLE parts (ledger text COLLATE \"C\", name text, entries jsonb,"
           " PRIMARY KEY(ledger,name)) ON COMMIT DROP;"]
    remaining = LIMIT + 65536
    for index, source in enumerate(plan["sources"]):
        require(set(source) == {"ledger", "projection_sha256", "global_revocations"}, "unexpected source fields")
        ledger, pin, globals_ = source["ledger"], source["projection_sha256"], source["global_revocations"]
        require(isinstance(ledger, str) and re.fullmatch("[0-9a-f]{32}", ledger) and ledger not in ledgers
                and digest(pin) and isinstance(globals_, list)
                and all(type(seq) is int and 0 < seq < 2**63 for seq in globals_)
                and sorted(set(globals_)) == globals_, "invalid source or global allocation")
        ledgers.add(ledger)
        with tempfile.TemporaryFile(dir=directory) as frozen:
            private_snapshot(packages / (ledger + ".tar"), frozen, pin, max_bytes=remaining)
            frozen.seek(0, 2)
            remaining -= frozen.tell()
            frozen.seek(0)
            with tarfile.open(fileobj=frozen, mode="r:") as archive:
                manifest, load = prepare(archive, directory, ledger=ledger, prefix=f"{index}-")
        sources.append([ledger, manifest["source_rows_sha256"]])
        stages.append([ledger, manifest["staged_inventory_sha256"]])
        sql.extend(load)
        # Check the original scope and require exact coverage in both directions
        # before marking a historical global event for display in the chosen scope.
        sequences = ",".join(str(seq) for seq in globals_)
        sql.append(sql_check(f"""ARRAY(SELECT (r->>'source_seq')::bigint FROM pg_temp.streams s,
            LATERAL jsonb_array_elements(s.entries) r WHERE s.name='staged_revocation'
            AND (r->>'tenant',r->>'project')=('*','*') ORDER BY 1)=ARRAY[{sequences}]::bigint[]"""))
        sql.extend([
            f"""INSERT INTO pg_temp.parts SELECT '{ledger}',s.name,coalesce((
                SELECT jsonb_agg(r || jsonb_build_object('source_ledger','{ledger}'::text) ||
                    CASE WHEN s.name='staged_revocation' AND (r->>'tenant',r->>'project')=('*','*')
                    THEN jsonb_build_object('source_tenant','*','source_project','*',
                        'tenant',:'tenant'::text,'project',:'project'::text) ELSE '{{}}'::jsonb END ORDER BY ord)
                FROM jsonb_array_elements(s.entries) WITH ORDINALITY e(r,ord)), '[]'::jsonb)
                FROM pg_temp.streams s;""",
            "TRUNCATE pg_temp.streams;",
        ])
    sql.append("""INSERT INTO pg_temp.streams
        SELECT p.name,coalesce(jsonb_agg(e.r ORDER BY p.ledger,e.ord)
               FILTER (WHERE e.ord IS NOT NULL),'[]'::jsonb)
        FROM pg_temp.parts p LEFT JOIN LATERAL jsonb_array_elements(p.entries)
        WITH ORDINALITY e(r,ord) ON true GROUP BY p.name;""")
    # Target receipt and permit identities span source ledgers. Source event
    # numbers and approval, challenge and grant references remain ledger-local.
    receipt_rows = ("SELECT FROM pg_temp.streams s,LATERAL jsonb_array_elements(s.entries) r"
                    " WHERE s.name='staged_execution_receipt'")
    sql.append(sql_check(f"NOT EXISTS ({receipt_rows} GROUP BY r->>'tenant',r->>'idempotency_key' HAVING count(*)>1)"))
    sql.append(sql_check(f"NOT EXISTS ({receipt_rows} AND r->>'permit' IS NOT NULL"
                         " GROUP BY r->>'permit' HAVING count(*)>1)"))

    def commitment(domain, items):
        return hashlib.sha256(json_bytes([domain, sorted(items)])).hexdigest()

    return commitment("writ-history-sources/1", sources), commitment("writ-history-stages/1", stages), sql
