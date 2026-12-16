"""Exercise native, independently encrypted common-cut backup and verified isolated restore."""
import os, sys, subprocess, tempfile, json, hashlib, contextlib, time
from pathlib import Path
product = Path(os.environ.get('WRIT_TEST_PG_SCHEMA_DIR', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(product))
from native_recovery import identity, pg_commitment, pg_schema_commitment, store_commitment
pg=Path(os.environ['WRIT_M10_TEST_PGBIN'])
admin=Path(os.environ["WRIT_TEST_NEO4J_ADMIN"]).resolve(strict=True)
os.environ.update(PATH=str(pg)+':'+os.environ['PATH'],NEO4J_HOME=str(admin.parent.parent))
os.umask(0o077)
def cmd(args, **kw):
    out=subprocess.run(args,capture_output=True,**kw)
    if out.returncode:
        raise ValueError((args,out.stderr[-1300:],out.stdout[-1300:]))
    return out.stdout
def graphconfig(r):
    conf=r/'conf';conf.mkdir(parents=True); data=r/'data';tx=r/'tx'
    (conf/'neo4j.conf').write_text(f"server.directories.data={data}\nserver.directories.transaction.logs.root={tx}\nserver.directories.logs={r/'logs'}\nserver.directories.run={r/'run'}\nserver.memory.heap.initial_size=96M\nserver.memory.heap.max_size=192M\nserver.memory.pagecache.size=32M\ndb.tx_log.preallocate=false\n")
    return conf,data,tx
with tempfile.TemporaryDirectory() as tmp,contextlib.ExitStack() as stack:
    r=Path(tmp)
    conf,data,tx=graphconfig(r/'source')
    stage_conf,stage_data,stage_tx=graphconfig(r/'recovered')
    os.environ['NEO4J_CONF']=str(conf)
    nodes=r/'nodes.csv';nodes.write_text('id:ID,:LABEL,tenant,project,memory_id,revision:long\ns,WritRecallScope,tenant,project,,1\nm,WritRecallNode,,,memory-1,1\n')
    edges=r/'edges.csv';edges.write_text(':START_ID,:END_ID,:TYPE\ns,m,WRIT_RECALL_CONTAINS\n')
    cmd([admin,'database','import','full','--nodes='+str(nodes),'--relationships='+str(edges),'--max-off-heap-memory=64M','--threads=1','--report-file='+str(r/'report'),'neo4j'])
    socketdir=r/'socket'; socketdir.mkdir()
    user=__import__('pwd').getpwuid(os.geteuid()).pw_name
    port=37459; os.environ.update(PGHOST=str(socketdir),PGPORT=str(port),PGUSER=user,PGDATABASE='postgres')
    datadir=r/'pg';cmd([pg/'initdb','--auth=peer','--locale=C','--encoding=UTF8','-D',datadir])
    cmd([pg/'pg_ctl','-D',datadir,'-l',r/'pg.log','-o',f"-p {port} -k {socketdir} -c listen_addresses='' -c shared_buffers=16MB",'-w','start'])
    stack.callback(cmd,[pg/'pg_ctl','-D',datadir,'-m','fast','-w','stop'])
    for db in ('ledger','sink','restored_ledger','restored_sink'):
        cmd(['createdb',db])
    service=r/'services';service.write_text(''.join(f"[{name}]\nhost={socketdir}\nport={port}\nuser={user}\ndbname={name}\n" for name in ('ledger','sink','restored_ledger','restored_sink')))
    os.environ['PGSERVICEFILE']=str(service)
    for db,files in [('ledger',('writer_admission','ledger_foundation','enterprise_accounting')),('sink',('effect_sink',))]:
        for f in files: cmd(['psql','-Xq','-v','ON_ERROR_STOP=1','-d',db,'-f',product / (f + '.sql')])
    fp='sha256:'+'f'*64
    cmd(['psql','-Xq','-v','ON_ERROR_STOP=1','-d','ledger','-c',f"""insert into writ_migration.writer_admission values('tenant','project',repeat('a',64),repeat('b',64),2,1);
       insert into writ_ledger.tenant_quota values ('tenant',100,0);
       insert into writ_ledger.execution_receipt(tenant,project,idempotency_key,fingerprint,status,permit) values ('tenant','project','key','{fp}','observed_success',1);
       create role adapter; create role successor; create role controller; create role coordinator;"""])
    cmd(['psql','-Xq','-v','ON_ERROR_STOP=1','-d','sink','-c',f"""insert into writ_effect_sink.epoch_adapter values('tenant','project',1,'adapter'), ('tenant','project',2,'successor');
       insert into writ_effect_sink.scope values('tenant','project','sink-1',repeat('a',64),repeat('b',64),2,true,'successor','controller','coordinator');
       insert into writ_effect_sink.dispatch_binding values('tenant','project',1,1,'{fp}','key');
       insert into writ_effect_sink.permit values('tenant','project',1,1,'{fp}','key','applied');"""])
    cert,key,profile,archive,members=[r/k for k in ('cert','key','profile','cohort.cms','members')]
    cmd(['/usr/bin/openssl','req','-x509','-newkey','rsa:3072','-noenc','-days','1','-subj','/CN=disposable-native-recovery','-out',cert,'-keyout',key])
    info=json.loads(cmd([admin,'database','info','--format=json','neo4j']))
    profile.write_text(json.dumps({'contract':'writ-native-pg-neo4j-recovery/2','generation':1,'max_bytes':50000000,
       'recipient_sha256':hashlib.sha256(cert.read_bytes()).hexdigest(),'ledger':identity('ledger','ledger',include_oid=True),'sink':identity('sink','sink',include_oid=True),

       'ledger_schema_sha256':pg_schema_commitment('ledger','ledger'),'sink_schema_sha256':pg_schema_commitment('sink','sink'),
       'ledger_rows_sha256':pg_commitment('ledger','ledger'),'sink_rows_sha256':pg_commitment('sink','sink'),
       'graph_name':'neo4j','graph_store_sha256':store_commitment(data/'databases/neo4j'),
       'graph_transaction':int(info['lastCommittedTransaction'])}))
    common=['--profile',profile,'--profile-sha256',hashlib.sha256(profile.read_bytes()).hexdigest(),'--recipient',cert,'--scratch',r]
    prog=[sys.executable,'-B',product / 'native_recovery.py']
    point=time.monotonic_ns()
    hdr=json.loads(cmd(prog+['capture',*common,'--ledger-service','ledger','--sink-service','sink','--neo4j-admin',admin,
                              '--graph-data',data,'--graph-transactions',tx,'--destination',archive]))
    loss=time.monotonic_ns()
    cmd(prog+['stage',*common,'--archive',archive,'--archive-sha256',hdr['archive_sha256'],'--key',key,'--destination',members])
    for name in ('ledger','sink'):
        cmd(['pg_restore','--exit-on-error','--single-transaction','-d','restored_'+name,members/(name+'.dump')])
    os.environ['NEO4J_CONF']=str(stage_conf)
    cmd([admin,'database','load','--from-path='+str(members),'neo4j'])
    cmd([admin,'database','check','--report-path='+tmp,'neo4j'])
    new=json.loads(cmd([admin,'database','info','--format=json','neo4j']))
    assert info==new,(info,new)
    assert store_commitment(stage_data/'databases/neo4j')==json.loads(profile.read_text())['graph_store_sha256']
    for name in ('ledger','sink'):
        assert pg_commitment('restored_'+name,name)==json.loads(profile.read_text())[name+'_rows_sha256']
    def verify(ledger, sink, pinned_profile=profile):
        return prog+["verify-restored","--profile",pinned_profile,"--profile-sha256",hashlib.sha256(pinned_profile.read_bytes()).hexdigest(),
                     "--scratch",r,"--ledger-service",ledger,"--sink-service",sink,
                     "--neo4j-admin",admin,"--graph-data",stage_data,"--graph-transactions",stage_tx]
    cmd(verify("restored_ledger","restored_sink"))
    for name,stmt in [('ledger','select permit,fingerprint,idempotency_key,status from writ_ledger.execution_receipt'),('sink','select permit,fingerprint,idempotency_key,outcome from writ_effect_sink.permit')]:
        before=cmd(['psql','-XqAt','-d',name,'-c',stmt]);after=cmd(['psql','-XqAt','-d','restored_'+name,'-c',stmt]);assert before==after and fp.encode() in after
    verified=time.monotonic_ns()
    cmd(["psql","-Xq","-v","ON_ERROR_STOP=1","-d","restored_sink","-c",
         "UPDATE writ_effect_sink.permit SET outcome='failed' WHERE permit=1"])
    mismatch=subprocess.run(verify("restored_ledger","restored_sink"),capture_output=True)
    assert mismatch.returncode != 0 and not mismatch.stdout
    cmd(["psql","-Xq","-v","ON_ERROR_STOP=1","-d","restored_sink","-c",
         "UPDATE writ_effect_sink.permit SET outcome='applied' WHERE permit=1"])
    # An existing version 1 profile still verifies the independently restored rows.
    old=json.loads(profile.read_text())
    old["contract"]="writ-native-pg-neo4j-recovery/1"
    for role in ("ledger","sink"):
        old[role].pop()
        del old[role+"_schema_sha256"]
    legacy=r/"legacy-profile"
    legacy.write_text(json.dumps(old))
    cmd(verify("restored_ledger","restored_sink",legacy))
    # Schema-only drift must refuse even when every original row still matches.
    cmd(["psql","-Xq","-v","ON_ERROR_STOP=1","-d","restored_sink","-c",
         "GRANT INSERT ON writ_effect_sink.permit TO adapter"])
    acl_drift=subprocess.run(verify("restored_ledger","restored_sink"),capture_output=True)
    assert acl_drift.returncode != 0 and not acl_drift.stdout
    cmd(['pg_restore','--exit-on-error','--single-transaction','-d','restored_ledger',members/'sink.dump'])
    co_located=subprocess.run(verify("restored_ledger","restored_ledger"),capture_output=True)
    assert co_located.returncode != 0 and not co_located.stdout
    cmd(["psql","-Xq","-v","ON_ERROR_STOP=1","-c","ALTER DATABASE ledger RENAME TO original_ledger"])
    with service.open("a") as config:
        config.write(f"[original_ledger]\nhost={socketdir}\nport={port}\nuser={user}\ndbname=original_ledger\n")
    renamed=subprocess.run(verify("original_ledger","restored_ledger"),capture_output=True)
    assert renamed.returncode != 0 and not renamed.stdout
    print(json.dumps({'capture_start_to_loss_ms':round((loss-point)/1e6,2),'loss_to_checked_native_stores_ms':round((verified-loss)/1e6,2),'archive_bytes':archive.stat().st_size,'graph_tx':info['lastCommittedTransaction'],'recovered_effect_permit':1,'intervening_writes':0}))
