"""Read one advisory metadata record from a process-selected local Recall authority."""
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
    parser.add_argument("memory_id")
    args = parser.parse_args()
    try:
        scope = Scope(args.tenant, args.project)
        store = SQLiteRecall(args.database, scope, args.store_generation)
        result = store.inspect_memory(scope, args.memory_id, time.time_ns() // 1_000_000_000,
                                      max_state_bytes=args.max_state_bytes)
    except (GraphUnavailable, OSError, ValueError):
        print('{"error":"inspection_unavailable"}')
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
