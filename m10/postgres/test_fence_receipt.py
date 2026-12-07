"""Exercise exact migration fence receipts against an isolated PostgreSQL database."""

from concurrent.futures import ThreadPoolExecutor

from test_concurrency import expect, query


SCOPE = "'writ-fence-receipt-test','project'"
SOURCE = "repeat('a',64),repeat('b',64)"
FIRST = "'36116cf9-6300-40a8-84c4-8fa35f71cd64'::uuid"
SECOND = "'9845dd07-94f9-4a53-875b-4c8ed6aec6ff'::uuid"
OTHER = "'6516326e-094c-4ed6-be3f-1702c0c26f31'::uuid"


def operation(function, epoch, operation_id, *, source=SOURCE, scope=SCOPE):
    return (
        f"SELECT predecessor_epoch,successor_epoch FROM "
        f"writ_migration.{function}({scope},{source},{epoch},{operation_id});"
    )


def refuse_receipt_mutation(timing, trigger_body):
    query(f"""
        BEGIN;
        CREATE FUNCTION writ_migration.mutate_test_receipt()
        RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN {trigger_body} RETURN NULL; END; $$;
        CREATE TRIGGER mutate_test_receipt {timing} INSERT ON writ_migration.fence_receipt
        FOR EACH ROW EXECUTE FUNCTION writ_migration.mutate_test_receipt();
        DO $$
        BEGIN
            BEGIN
                PERFORM * FROM writ_migration.advance_fence_with_receipt({SCOPE},{SOURCE},1,{FIRST});
                RAISE EXCEPTION 'receipt insertion did not fail the advance';
            EXCEPTION WHEN raise_exception THEN
                IF SQLERRM <> 'migration fence receipt did not persist' THEN
                    RAISE;
                END IF;
            END;
            IF (SELECT epoch FROM writ_migration.read_admission({SCOPE},{SOURCE},NULL))
                IS DISTINCT FROM 1::bigint THEN
                RAISE EXCEPTION 'failed receipt insertion advanced the fence';
            END IF;
        END;
        $$;
        ROLLBACK;
    """)


def main():
    query(f"INSERT INTO writ_migration.writer_admission VALUES ({SCOPE},{SOURCE},1,NULL);")
    try:
        first_write = operation("advance_fence_with_receipt", 1, FIRST)
        first_receipt = operation("read_fence_receipt", 1, FIRST)
        expect(query(f"BEGIN; {first_write} ROLLBACK;"), "1|2")
        expect(query(first_receipt), "")
        refuse_receipt_mutation("BEFORE", "")
        refuse_receipt_mutation(
            "AFTER", "DELETE FROM writ_migration.fence_receipt WHERE tenant = NEW.tenant "
            "AND project = NEW.project AND operation_id = NEW.operation_id;",
        )
        expect(query(first_receipt), "")

        with ThreadPoolExecutor(max_workers=2) as clients:
            expect(list(clients.map(query, (first_write, first_write))), ["1|2", "1|2"])
            expect(query(first_receipt), "1|2")
            second_write = operation("advance_fence_with_receipt", 2, SECOND)
            contested = operation("advance_fence_with_receipt", 2, OTHER)
            expect(sorted(clients.map(query, (second_write, contested))), ["", "2|3"])
            receipts = [operation("read_fence_receipt", 2, item) for item in (SECOND, OTHER)]
            expect(sorted(clients.map(query, receipts)), ["", "2|3"])

        expect(query(first_write), "1|2")
        expect(query(operation("advance_fence_with_receipt", 3, FIRST)), "")
        expect(query(operation("read_fence_receipt", 1, FIRST, source="repeat('b',64),repeat('a',64)")), "")
        expect(query(operation("read_fence_receipt", 1, FIRST, scope="'other-tenant','project'")), "")
        expect(query(f"SELECT epoch,admitted_epoch FROM writ_migration.read_admission({SCOPE},{SOURCE},NULL);"), "3|")
        expect(query("SELECT count(*) FROM writ_migration.fence_receipt "
                     "WHERE tenant='writ-fence-receipt-test' AND project='project';"), "2")
    finally:
        query("DELETE FROM writ_migration.fence_receipt "
              "WHERE tenant='writ-fence-receipt-test' AND project='project';"
              "DELETE FROM writ_migration.writer_admission "
              "WHERE tenant='writ-fence-receipt-test' AND project='project';")


if __name__ == "__main__":
    main()
