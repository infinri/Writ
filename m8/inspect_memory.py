"""Read visible advisory memory metadata from a process-selected local Recall authority."""
import argparse
import json
import time

from durable_recall import SQLiteRecall
from recall_fixture import GraphUnavailable, Scope


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("tenant")
    parser.add_argument("project")
    parser.add_argument("store_generation")
    parser.add_argument("max_state_bytes", type=int)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("memory_id", nargs="?")
    mode.add_argument("--list", metavar="PAGE_SIZE", type=int)
    parser.add_argument("--query")
    parser.add_argument("--after", metavar="MEMORY_ID")
    parser.add_argument("--expected-revision", type=int)
    args = parser.parse_args()
    try:
        scope = Scope(args.tenant, args.project)
        store = SQLiteRecall(args.database, scope, args.store_generation)
        now = time.time_ns() // 1_000_000_000
        if args.list is not None:
            if args.query is not None:
                if args.after is not None or args.expected_revision is not None:
                    parser.error("identifier search takes no list cursor")
                result = store.search_memory_ids(scope, now, args.query, args.list, args.max_state_bytes)
            else:
                result = store.list_memories(scope, now, limit=args.list, max_state_bytes=args.max_state_bytes,
                                             after=args.after, expected_revision=args.expected_revision)
        else:
            if args.after is not None or args.expected_revision is not None or args.query is not None:
                parser.error("pagination requires --list")
            result = store.inspect_memory(scope, args.memory_id, now, max_state_bytes=args.max_state_bytes)
    except (GraphUnavailable, OSError, ValueError):
        print('{"error":"inspection_unavailable"}')
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
