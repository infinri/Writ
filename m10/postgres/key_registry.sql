-- Apply as the schema owner. One database is one key registry: a revoked
-- digest must stay revoked under every key ID, purpose, project and tenant.
BEGIN;
CREATE TABLE writ_ledger.key_registry (
    key_id text COLLATE "C" PRIMARY KEY CHECK (octet_length(key_id) <= 64
        AND key_id ~ '^(ingress|permit|acceptance-record|runner-attestation)/[a-z0-9._-]+$'),
    purpose text COLLATE "C" NOT NULL CHECK (purpose = split_part(key_id, '/', 1)),
    material_digest text COLLATE "C" NOT NULL UNIQUE CHECK (material_digest ~ '^sha256:[0-9a-f]{64}$')
);

CREATE TABLE writ_ledger.key_revocation (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    epoch bigint NOT NULL CHECK (epoch > 0),
    recorded_by name NOT NULL,
    scope text COLLATE "C" NOT NULL CHECK (scope IN ('key_id','material')),
    key_id text COLLATE "C" REFERENCES writ_ledger.key_registry (key_id),
    purpose text COLLATE "C" NOT NULL CHECK (purpose IN ('ingress','permit','acceptance-record','runner-attestation')),
    material_digest text COLLATE "C" NOT NULL CHECK (material_digest ~ '^sha256:[0-9a-f]{64}$'),
    revoked_at text NOT NULL CHECK (revoked_at <> ''),
    -- OsActor::document contains only the canonical OS peer fields. The TLS
    -- login is captured separately. A key custodian obtains the actor from
    -- the protected local peer endpoint before it submits the transaction.
    actor text NOT NULL CHECK (
        actor COLLATE "C" ~ '^[{]"endpoint":"admin[.]sock","os_principal":"uid:(0|[1-9][0-9]{0,9})","pid":(0|-?[1-9][0-9]{0,9}),"principal_kind":"os","verified_by":"so_peercred"[}]$'
        AND substring(actor::jsonb->>'os_principal' FROM 5)::bigint BETWEEN 0 AND 4294967295
        AND (actor::jsonb->>'pid')::bigint BETWEEN -2147483648 AND 2147483647
    ),
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 512),
    CHECK (scope = 'material' OR key_id IS NOT NULL),
    UNIQUE (scope, material_digest),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);
CREATE INDEX key_revocation_id ON writ_ledger.key_revocation (key_id);
CREATE INDEX key_revocation_digest ON writ_ledger.key_revocation (material_digest);

-- All changes acquire the admission fence first, then the registry's write
-- lock. Key changes are rare. This orders conflicting IDs, unregistered
-- digests and preemptive material revocations across project fences.
CREATE FUNCTION writ_ledger.admit_key(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_id text, p_purpose text, p_material text
) RETURNS TABLE (epoch bigint, outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    prior writ_ledger.key_registry;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'key authority requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(p_tenant,p_project,p_source,p_staged,true);
    IF epoch = p_epoch THEN
        LOCK TABLE writ_ledger.key_registry IN SHARE ROW EXCLUSIVE MODE;
        IF EXISTS (SELECT FROM writ_ledger.key_revocation WHERE key_id = p_id OR material_digest = p_material) THEN
            outcome := 'revoked';
        ELSE
            SELECT * INTO prior FROM writ_ledger.key_registry WHERE key_id = p_id;
            IF FOUND THEN
                outcome := CASE WHEN prior.purpose = p_purpose AND prior.material_digest = p_material
                                THEN 'admitted' ELSE 'id_conflict' END;
            ELSIF EXISTS (SELECT FROM writ_ledger.key_registry WHERE material_digest = p_material) THEN
                outcome := 'material_conflict';
            ELSIF p_purpose IS DISTINCT FROM split_part(p_id,'/',1) THEN
                outcome := 'id_conflict';
            ELSE
                INSERT INTO writ_ledger.key_registry VALUES (p_id,p_purpose,p_material);
                IF NOT FOUND THEN RAISE EXCEPTION 'key admission did not persist'; END IF;
                outcome := 'admitted';
            END IF;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;

-- Only the designated registry custodian may receive EXECUTE. A material
-- revocation may precede registration. A by-ID revocation must name the
-- actual registered ID, purpose and digest.
CREATE FUNCTION writ_ledger.revoke_key(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_id text, p_purpose text, p_material text, p_at text, p_actor text, p_reason text
) RETURNS TABLE (epoch bigint, recorded boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    prior writ_ledger.key_registry;
    requested_scope text := CASE WHEN p_id IS NULL THEN 'material' ELSE 'key_id' END;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'key authority requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(p_tenant,p_project,p_source,p_staged,true);
    recorded := false;
    IF epoch = p_epoch THEN
        LOCK TABLE writ_ledger.key_registry IN SHARE ROW EXCLUSIVE MODE;
        SELECT * INTO prior FROM writ_ledger.key_registry WHERE material_digest = p_material;
        IF (p_id IS NULL OR (prior.key_id IS NOT NULL AND p_id = prior.key_id))
           AND (prior.key_id IS NULL OR p_purpose = prior.purpose)
           AND NOT EXISTS (SELECT FROM writ_ledger.key_revocation
                           WHERE material_digest = p_material AND purpose <> p_purpose) THEN
            IF NOT EXISTS (SELECT FROM writ_ledger.key_revocation
                           WHERE material_digest = p_material AND scope = requested_scope) THEN
                INSERT INTO writ_ledger.key_revocation
                    (tenant,project,epoch,recorded_by,scope,key_id,purpose,material_digest,revoked_at,actor,reason)
                VALUES (p_tenant,p_project,p_epoch,session_user,requested_scope,prior.key_id,p_purpose,
                        p_material,p_at,p_actor,p_reason);
                IF NOT FOUND THEN RAISE EXCEPTION 'key revocation did not persist'; END IF;
            END IF;
            recorded := true;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;

-- A consuming transaction must hold this lock until its own commit. The
-- standalone broker lookup only establishes the status during that call.
CREATE FUNCTION writ_ledger.key_revoked(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_id text, p_material text
) RETURNS TABLE (epoch bigint, revoked boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'key authority requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(p_tenant,p_project,p_source,p_staged,true);
    IF epoch = p_epoch THEN
        LOCK TABLE writ_ledger.key_registry IN SHARE MODE;
        SELECT EXISTS (SELECT FROM writ_ledger.key_revocation WHERE key_id = p_id OR material_digest = p_material)
        INTO revoked;
    END IF;
    RETURN NEXT;
END;
$$;

REVOKE ALL ON FUNCTION writ_ledger.admit_key(text,text,text,text,bigint,text,text,text),
    writ_ledger.revoke_key(text,text,text,text,bigint,text,text,text,text,text,text),
    writ_ledger.key_revoked(text,text,text,text,bigint,text,text) FROM PUBLIC;
COMMIT;
