-- Run with psql -v ON_ERROR_STOP=1 after applying writer_admission.sql.
BEGIN;
INSERT INTO writ_migration.writer_admission
VALUES ('tenant-a', 'project', repeat('a', 64), repeat('b', 64), 1, NULL),
       ('tenant-b', 'project', repeat('a', 64), repeat('b', 64), 1, NULL);

DO $$
DECLARE
    source constant text := repeat('a', 64);
    staged constant text := repeat('b', 64);
    result writ_migration.writer_admission;
BEGIN
    SELECT * INTO STRICT result
    FROM writ_migration.read_admission('tenant-a', 'project', source, staged, 1);
    IF result.admitted_epoch IS NOT NULL OR EXISTS (
        SELECT FROM writ_migration.read_admission('tenant-a', 'project', staged, source, NULL)
    ) THEN
        RAISE EXCEPTION 'Did not distinguish unadmitted state from a conflicting binding';
    END IF;

    IF EXISTS (SELECT FROM writ_migration.record_admission('tenant-a', 'project', staged, source, 1))
        OR EXISTS (SELECT FROM writ_migration.record_admission('tenant-a', 'project', source, staged, 2))
    THEN
        RAISE EXCEPTION 'Admitted the wrong migration or epoch';
    END IF;

    SELECT * INTO STRICT result
    FROM writ_migration.record_admission('tenant-a', 'project', source, staged, 1);
    IF result.admitted_epoch IS DISTINCT FROM 1 THEN
        RAISE EXCEPTION 'Expected the first admission';
    END IF;

    SELECT * INTO STRICT result
    FROM writ_migration.advance_fence('tenant-a', 'project', source, staged, 1);
    IF result.epoch <> 2 OR result.admitted_epoch IS DISTINCT FROM 1 THEN
        RAISE EXCEPTION 'Fence did not preserve the first admission';
    END IF;
    IF EXISTS (SELECT FROM writ_migration.advance_fence('tenant-a', 'project', source, staged, 1)) THEN
        RAISE EXCEPTION 'Advanced an already superseded fence';
    END IF;
    IF EXISTS (SELECT FROM writ_migration.read_admission('tenant-a', 'project', source, staged, 1)) THEN
        RAISE EXCEPTION 'Read back an obsolete fence';
    END IF;
    SELECT * INTO STRICT result
    FROM writ_migration.read_admission('tenant-a', 'project', source, staged, NULL);
    IF result.epoch <> 2 OR result.admitted_epoch IS DISTINCT FROM 1 THEN
        RAISE EXCEPTION 'Did not discover the committed admission and fence';
    END IF;

    SELECT * INTO STRICT result
    FROM writ_migration.record_admission('tenant-a', 'project', source, staged, 2);
    IF result.admitted_epoch IS DISTINCT FROM 1 THEN
        RAISE EXCEPTION 'Overwrote the first admission';
    END IF;

    SELECT * INTO STRICT result FROM writ_migration.writer_admission WHERE tenant = 'tenant-b';
    IF result.epoch <> 1 OR result.admitted_epoch IS NOT NULL THEN
        RAISE EXCEPTION 'Changed an unrelated scope';
    END IF;
END;
$$;
ROLLBACK;
