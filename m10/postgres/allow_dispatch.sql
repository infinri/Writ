-- Commit only an existing live, grantless, ordinary ALLOW reservation under its current authorities.
BEGIN;
CREATE FUNCTION writ_ledger.dispatch_reserved_allow(t text,p text,s text,g text,e bigint,
    seal text,material text,k text,fp text,kind text,bundle text)
RETURNS TABLE(epoch bigint,permit_number bigint,outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE existing record; auth writ_ledger.authorization_revision; policy writ_ledger.acceptance_policy_revision;
BEGIN
    SELECT * INTO STRICT existing FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,seal,material,k,fp,NULL);
    epoch:=existing.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    IF NOT existing.seal_current THEN outcome:='seal'; RETURN NEXT; RETURN; END IF;
    IF existing.status IS DISTINCT FROM 'reserved' THEN outcome:='conflict'; RETURN NEXT; RETURN; END IF;
    IF NOT EXISTS(SELECT FROM writ_ledger.takeover_sink sink WHERE sink.tenant=t AND sink.project=p
        AND sink.sink_login<>session_user::regrole) OR EXISTS(SELECT FROM writ_ledger.sink_drain d
        WHERE (d.tenant,d.project,d.predecessor)=(t,p,e)) THEN outcome:='authority'; RETURN NEXT; RETURN; END IF;
    SELECT a.* INTO auth FROM writ_ledger.authorization_revision a WHERE a.tenant=t AND a.project=p
        ORDER BY a.revision DESC LIMIT 1;
    SELECT a.* INTO policy FROM writ_ledger.acceptance_policy_revision a WHERE a.tenant=t AND a.project=p
        ORDER BY a.revision DESC LIMIT 1;
    IF auth.bundle_sha IS NULL OR auth.bundle_sha IS DISTINCT FROM bundle OR policy.revision IS NULL
        OR policy.prerequisites ? kind OR NOT EXISTS(SELECT FROM writ_ledger.allow_reservation_event a WHERE
        (a.tenant,a.project,a.idempotency_key,a.authorization_revision,a.acceptance_revision,a.epoch,a.seal_key,a.seal_material,a.kind)
        =(t,p,k,auth.revision,policy.revision,e,seal,material,dispatch_reserved_allow.kind)) THEN outcome:='authority'; RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.tenant_quota q WHERE q.tenant=t FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'dispatch quota missing'; END IF;
    UPDATE writ_ledger.permit_allocator SET next_permit=next_permit+1 WHERE singleton RETURNING next_permit-1 INTO STRICT permit_number;
    UPDATE writ_ledger.execution_receipt r SET status='dispatched',permit=permit_number WHERE
        (r.tenant,r.project,r.idempotency_key,r.fingerprint,r.status)=(t,p,k,fp,'reserved') AND r.grant_label IS NULL;
    IF NOT FOUND OR NOT EXISTS(SELECT FROM writ_ledger.sink_dispatch d WHERE
        (d.tenant,d.project,d.idempotency_key,d.fingerprint,d.permit,d.epoch,d.source_digest,d.staged_digest)=(t,p,k,fp,permit_number,e,s,g)) THEN
        RAISE EXCEPTION 'dispatch not atomically bound to independent sink';
    END IF;
    outcome:='dispatched';
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.dispatch_reserved_allow(text,text,text,text,bigint,text,text,text,text,text,text) FROM PUBLIC;
COMMIT;
