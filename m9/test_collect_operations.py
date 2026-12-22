"""Exercise measured source collection and the installed scoped operations UI."""
from argparse import Namespace
from datetime import UTC, datetime
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import unittest

ROOT = Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", Path(__file__).resolve().parents[1])).resolve()
SQL = ROOT / "m9/management/src"
spec = importlib.util.spec_from_file_location("collect_operations", ROOT / "m9/collect_operations.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)
collect = collector.collect


class Reports(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = int(time.time())
        self.scope = ("tenant","project")
        self.observer = self.create("observer", SQL/"operations_catalog.sql", SQL/"operations_observations.sql")
        self.observer.execute("INSERT INTO installation_observer VALUES(1,'owner','generation')")
        self.audit = self.create("audit", ROOT/"m6/management/src/audit_replica.sql")
        self.base = dict(observer=self.root/"observer", owner="owner", generation="generation",
                         tenant="tenant", project="project", subject="reader", valid_until=self.now+1000)
        self.stamp = "sha256:"+"a"*64

    def create(self, name, *schemas):
        db = sqlite3.connect(self.root/name, isolation_level=None)
        self.addCleanup(db.close)
        for schema in schemas:
            db.executescript(schema.read_text())
        return db

    def event(self, n, kind, status, payload, project="project"):
        occurred = datetime.fromtimestamp(self.now-2, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.audit.execute("INSERT INTO audit_events VALUES(?,?,?,?,?,?,NULL,NULL,'reader','action',?,'v',?)",
                           ("tenant",project,n,f"event-{n}",kind,occurred,status,json.dumps(payload)))

    def audit_pass(self):
        return collect(Namespace(**self.base, command="audit", source=self.root/"audit", source_generation="journal"))

    def test_scope_replay_and_changed_source(self):
        self.event(1, "effect.reconcile", "unknown_reconcile", {"attempt_id":"first"})
        self.event(1, "effect.receipt", "observed_failure", {"attempt_id":"foreign"}, "other")
        self.assertFalse(self.audit_pass()["more"])
        self.assertEqual(self.observer.execute("SELECT reference FROM warning_item").fetchall(), [("first",)])
        self.event(2, "effect.reconcile", "observed_success", {"attempt_id":"first"})
        self.assertEqual(self.audit_pass()["through"], 2)
        self.assertEqual(self.observer.execute("SELECT count(*) FROM warning_item").fetchone(), (0,))
        self.audit_pass()
        self.assertEqual(self.observer.execute("SELECT count(*) FROM metric_event").fetchone(), (2,))
        self.audit.execute("UPDATE audit_events SET status='x' WHERE sequence=2")
        with self.assertRaises(ValueError):
            self.audit_pass()

    @unittest.skipUnless(os.environ.get("WRIT_TEST_MANAGEMENT"), "installed management CLI required")
    def test_installed_reads_actual_owners_and_sampled_process(self):
        core = ROOT/"m6/management/src"
        id_db = self.create("identity", *(core/(name+".sql") for name in ("identity","installation_admins",
            "memory_stewards", "knowledge_curators", "identity_audit_order", "knowledge_operators")))
        id_db.execute("INSERT INTO principals VALUES('reader','management',1)")
        id_db.execute("INSERT INTO scoped_grants VALUES('reader','tenant','project','viewer')")
        id_db.execute("INSERT INTO knowledge_curators VALUES('reader','tenant','project')")
        token = b"ordinary-management-reference-reader"
        id_db.execute("INSERT INTO credentials VALUES(?,'reader',0,4102444800,0)",
                      ("sha256:"+sha256(token).hexdigest(),))
        (self.root/"credential").write_bytes(token)
        (self.root/"credential").chmod(0o600)
        store = self.create("management", core/"store.sql")
        store.executescript("PRAGMA application_id=0x57524431; PRAGMA user_version=1;")
        pol = self.create("knowledge", SQL/"knowledge_policy.sql", SQL/"imports.sql", SQL/"source_health.sql")
        pol.execute("INSERT INTO knowledge_publications VALUES('tenant','project',?,1,?,1)",(self.stamp,self.stamp))
        pol.execute("INSERT INTO knowledge_sources VALUES('tenant','project',?,3,8)",("import/"+self.stamp,))
        pol.execute("INSERT INTO knowledge_import_jobs VALUES(?,'tenant','project','reader','sample','v','document',"
                    "1,2,1,'indexed',1,0,NULL,NULL,1,NULL)",(self.stamp,))
        collect(Namespace(**self.base, command="knowledge", source=self.root/"knowledge"))
        for i in range(1, 21):
            self.event(i, "decision", "unavailable" if i==1 else "allow", {"duration_us": i})
        self.event(21, "effect.reconcile", "unknown_reconcile", {"attempt_id":"pending"})
        self.audit_pass()
        allocated = self.root/"component"
        allocated.mkdir()
        (allocated/"data").write_bytes(os.urandom(8192))
        ticks = int(Path("/proc/self/stat").read_text().rsplit(")",1)[1].split()[19])
        sample = collect(Namespace(**self.base, command="resources", component="indexes",
                                   pid=os.getpid(), start_ticks=ticks, directory=allocated))
        self.assertGreater(sample["rss_bytes"], 0)
        self.assertGreaterEqual(sample["disk_bytes"], 8192)
        self.observer.execute("INSERT INTO warning_snapshot(tenant,project,subject,class,observed_at,valid_until,"
                              "digest,pending_count) VALUES('tenant','project','reader','pending_approval',?,?,?,3)",
                              (self.now,self.now+1000,self.stamp))
        env = os.environ | {"WRIT_MANAGEMENT_IDENTITY_DB":str(self.root/"identity"),
                            "WRIT_OPERATIONS_DB":str(self.root/"observer"),
                            "WRIT_OPERATIONS_OWNER":"owner","WRIT_OPERATIONS_GENERATION":"generation"}
        def run(op, project="project", html=False, otlp=False, **fields):
            args = [env["WRIT_TEST_MANAGEMENT"],"operations",str(self.root/"management"),str(self.root/"credential")]
            body = {"version":"/manage/v1","scope":{"tenant":"tenant","project":project},"operation":op,**fields}
            if otlp:
                args.append("--otlp")
            if html:
                args.append("--html")
            call = subprocess.run(args, input=json.dumps(body), text=True, capture_output=True, env=env)
            return call.stdout if html else json.loads(call.stdout)
        export = run("control.metrics", otlp=True, window="1h")["resourceMetrics"][0]
        metrics = {m["name"]: m["gauge"]["dataPoints"] for m in export["scopeMetrics"][0]["metrics"]}
        self.assertEqual(metrics["writ.decision_p95_us"][0]["asInt"], "19")
        self.assertEqual(len(metrics["writ.peak_rss_bytes"]), 1)
        self.assertFalse(run("control.metrics", project="other", otlp=True, window="1h")["ok"])
        for window in ("1h","24h","7d"):
            data = run("control.metrics", window=window)["result"]
            comps = {r["component"]:r for r in data["components"]}
            self.assertEqual(comps["kernel"]["decision_p95_us"],19)
            self.assertEqual(comps["kernel"]["error_rate_basis_points"],500)
            self.assertEqual(comps["broker"]["broker_outcomes"]["unknown_reconcile"],1)
            self.assertEqual(comps["indexes"]["peak_rss_bytes"],sample["rss_bytes"])
            self.assertIsNone(comps["graph"]["peak_disk_bytes"])
        self.assertIn("Best-effort",run("control.metrics", window="1h", html=True))
        summary = run("control.warnings")["result"]
        warning = next(c for c in summary["classes"] if c["class"]=="stale_index")
        self.assertEqual(warning["count"],1)
        self.assertEqual(run("control.warnings",**{"class":"stale_index","snapshot":warning["snapshot"]})
                         ["result"]["classes"][0]["items"],[self.stamp])
        html = run("control.warnings", html=True)
        self.assertIn("/view/approvals?",html)
        self.assertIn("class=stale_index",html)
        self.assertNotIn("items",run("control.warnings", **{"class":"pending_approval"})["result"]["classes"][0])
        self.assertFalse(run("control.metrics",project="other",window="1h")["ok"])
        self.observer.execute("UPDATE warning_snapshot SET observed_at=0,valid_until=1 WHERE class='stale_index'")
        self.assertFalse(run("control.warnings", **{"class":"stale_index","snapshot":warning["snapshot"]})["ok"])


if __name__ == "__main__":
    unittest.main()
