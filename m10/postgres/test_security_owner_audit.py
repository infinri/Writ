"""Read real enterprise transactions through the scoped audit custodian and retained head."""

import json
from test_audit_retention import command

OWNER, CUSTODIAN = "fixture_owner", "retention_custodian"
EXPECTED = {
    "identity-driver": {"enrollment", "enrollment_links", "enrollment_withdrawn",
                        "challenge_issued", "challenge_verified", "review_intent"},
    "key-custodian": {"key_admitted", "key_revoked"},
}
command(OWNER, """GRANT CONNECT ON DATABASE postgres TO retention_custodian;
GRANT EXECUTE ON FUNCTION writ_ledger.read_audit_segment(
    text,text,text,text,bigint,bigint,bytea) TO retention_custodian""")
readback = {}
for project, expected in EXPECTED.items():
    epoch = int(command(OWNER, f"""SELECT epoch FROM writ_migration.writer_admission
                     WHERE tenant='integration' AND project='{project}'"""))
    scope = f"'integration','{project}',repeat('a',64),repeat('b',64),{epoch}"
    close = f"""SELECT encode((writ_ledger.close_audit_segment({scope},0,decode(repeat('00',32),'hex'))).segment_digest,'hex')"""
    command(CUSTODIAN, close, ok=False)
    command(OWNER, f"""INSERT INTO writ_ledger.scope_role VALUES('integration','{project}','retention_custodian');
                       INSERT INTO writ_ledger.audit_segment_custodian VALUES('integration','{project}','retention_custodian')""")
    pin = command(CUSTODIAN, close)
    assert len(pin) == 64
    read = f"SELECT convert_from(payload,'UTF8') FROM writ_ledger.read_audit_segment({scope},0,decode('{pin}','hex'))"
    all_rows = command(CUSTODIAN, read)
    assert command(CUSTODIAN, read) == all_rows
    facts = [row[2] for row in map(json.loads, all_rows.splitlines()) if len(row) == 3]
    assert {f[3] for f in facts} == expected, [f[3] for f in facts]
    assert all(f[0:3] == ["writ-enterprise-security-fact/1", "integration", project] for f in facts)
    assert len({(f[3], f[4]) for f in facts}) == len(facts)
    sensitive = ("credential", "nonce", "token_digest", "subject_id", "linked", "reason")
    assert all(not set(f[7]) & set(sensitive) for f in facts)
    command(CUSTODIAN, read.replace(pin, "00"*32), ok=False)
    readback[project] = read

# The owning row is consulted again on readback. Even tampering by the
# disposable schema owner cannot produce the original independently pinned export.
seq = int(command(OWNER, """SELECT sequence FROM writ_ledger.key_revocation
    WHERE tenant='integration' AND project='key-custodian' AND reason='original' ORDER BY sequence LIMIT 1"""))
command(OWNER, f"UPDATE writ_ledger.key_revocation SET reason='changed' WHERE sequence={seq}")
command(CUSTODIAN, readback["key-custodian"], ok=False)
command(OWNER, f"UPDATE writ_ledger.key_revocation SET reason='original' WHERE sequence={seq}")
command(CUSTODIAN, readback["key-custodian"])
print("scoped enterprise security export verified: enrollment, withdrawal, links, issued and verified challenge, review intent, admitted and revoked keys")
