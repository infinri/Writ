-- Current operator-authorized acceptance requirements. Historic imports never
-- populate this table. The custodian privilege is separate from runtime reads.
BEGIN;
CREATE TABLE writ_ledger.acceptance_policy_custodian (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, login_role regrole NOT NULL,
    PRIMARY KEY (tenant, project, login_role),
    FOREIGN KEY (tenant, project, login_role) REFERENCES writ_ledger.scope_role (tenant, project, login_role)
);
CREATE TABLE writ_ledger.acceptance_policy_revision (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    requirements text NOT NULL, prerequisites jsonb NOT NULL,
    issued_at text NOT NULL, operator_id text NOT NULL, issuer text NOT NULL,
    channel text NOT NULL, evidence_ref text NOT NULL,
    epoch bigint NOT NULL, recorded_by name NOT NULL,
    PRIMARY KEY (tenant,project,revision),
    FOREIGN KEY (tenant,project) REFERENCES writ_migration.writer_admission (tenant,project),
    CHECK (jsonb_typeof(prerequisites) = 'object'),
    CHECK (requirements::jsonb ->> 'acceptance_policy_bundle_sha' IS NOT NULL),
    CHECK (operator_id <> '' AND issuer <> '' AND channel <> '' AND evidence_ref <> '')
);
CREATE FUNCTION writ_ledger.publish_acceptance_policy(
    t text,p text,s text,g text,e bigint,expected bigint,requirements text,prerequisites text,
    issued_at text,operator_id text,issuer text,channel text,evidence_ref text
) RETURNS TABLE (epoch bigint, revision bigint, committed boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    prior writ_ledger.acceptance_policy_revision;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'policy authority requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch = e THEN
        PERFORM FROM writ_ledger.acceptance_policy_custodian c
        WHERE c.tenant=t AND c.project=p AND c.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname=session_user)
        FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'acceptance policy custodian required' USING ERRCODE = '42501'; END IF;
        SELECT r.* INTO prior FROM writ_ledger.acceptance_policy_revision r
        WHERE r.tenant=t AND r.project=p ORDER BY r.revision DESC LIMIT 1;
        revision := coalesce(prior.revision,0);
        IF revision = expected + 1 AND (prior.requirements, prior.prerequisites, prior.operator_id,
            prior.issuer, prior.channel, prior.evidence_ref) IS NOT DISTINCT FROM
            (requirements, prerequisites::jsonb, operator_id, issuer, channel, evidence_ref) THEN
            committed := false;
        ELSIF expected = revision THEN
            revision := revision + 1;
            INSERT INTO writ_ledger.acceptance_policy_revision VALUES
              (t,p,revision,requirements,prerequisites::jsonb,issued_at,operator_id,issuer,channel,evidence_ref,e,session_user);
            IF NOT FOUND THEN RAISE EXCEPTION 'acceptance policy did not persist'; END IF;
            committed := true;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;
CREATE FUNCTION writ_ledger.read_acceptance_prerequisites(
    t text,p text,s text,g text,e bigint,kind text
) RETURNS TABLE (epoch bigint, revision bigint, policy_sha text, states text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'policy authority requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch = e THEN
        SELECT r.revision,r.requirements::jsonb ->> 'acceptance_policy_bundle_sha',
               ARRAY(SELECT jsonb_array_elements_text(r.prerequisites -> kind))
        INTO revision,policy_sha,states FROM writ_ledger.acceptance_policy_revision r
        WHERE r.tenant=t AND r.project=p ORDER BY r.revision DESC LIMIT 1;
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.publish_acceptance_policy(text,text,text,text,bigint,bigint,text,text,text,text,text,text,text),
    writ_ledger.read_acceptance_prerequisites(text,text,text,text,bigint,text) FROM PUBLIC;
COMMIT;
