# M8 disposable Neo4j verification

Neo4j 5.26 LTS supports Java SE 17 and 21. The disposable Linux x86-64
instance uses Debian trixie OpenJDK 21 headless to avoid a JDK, desktop
runtime, and global installation. The cached Debian InRelease verified
against the Debian archive keyring. The downloaded headless JRE matched
the SHA-256 in the authenticated package index. Extracting it locally
required pointing the package's absolute links back to the matching
configuration files inside its extraction directory.

| Input | Exact identity | SHA-256 |
| --- | --- | --- |
| Neo4j Community archive | 5.26.32 Linux tarball | `d279ae6a9b38034280681a558b0cd222dce89f87cc3d9867f1f7bd28ef5ebc30` |
| Debian OpenJDK headless JRE | `21.0.13+9-1~deb13u2` amd64 | `7334a11777942862fa97f8d16f23a391f85e6c3a3fc8ea73e0cc30adc52c8299` |

[Neo4j Java requirements](https://neo4j.com/docs/operations-manual/current/installation/requirements/) ·
[Neo4j published checksum](https://dist.neo4j.org/neo4j-community-5.26.32-unix.tar.gz.sha256)

The disposable server uses a generated synthetic password, telemetry
disabled, a 128–256 MiB heap, 64 MiB page cache, authenticated HTTP and
Bolt on loopback, and no external listeners. From the first startup log
message to the started event, a fresh Bolt-only start took 3.65 seconds.
A subsequent start with HTTP and Bolt took 4.76 seconds over the same
log interval. The measurements exclude shell and JVM startup before logging.

## Conventional measurement

All arms used a 1,024-node directed chain with 1,023 edges, 100 serial
lookups, and origin `(i * 17) % 1020`. Each lookup checked the expected
ordered five nodes.

| Arm | Graph setup | Query p95 | Serial queries/s | Memory and storage |
| --- | ---: | ---: | ---: | --- |
| In-process Recall | 2.65 ms | 59.01 ms | 30.7 | 30,288 KiB peak process RSS |
| SQLite Recall | 129.49 ms | 122.19 ms | 10.5 | 37,000 KiB peak process RSS, 827,392-byte DB |
| Neo4j raw Query API | 991.79 ms | 18.67 ms | 84.3 | 454,896 KiB sampled server RSS, 517 MiB data directory including preallocated logs |

The Neo4j arm measured a warm connection and raw four-hop indexed Cypher
traversal with ten warmup requests. Setup timed two commits for the nodes
and edges after the uniqueness constraint was installed. The local
reference arms exercised the full advisory path, including validation
against the authoritative store, and ran concurrently. These preliminary
numbers characterize different boundaries. Use an adapter run with the
same authoritative validation path for a performance comparison.

The Query API is available from the approved vendor documentation.
The sandbox policy denies the canonical Rust crate index for `neo4rs`.
The dependency lock remains unchanged. A locally exercised Query API
adapter and Rust production driver qualification are separate milestones
within the existing GraphPort design.

## End-to-end advisory adapter

The Python Query API adapter used the same advisory walk and fresh SQLite
authority check as the SQLite reference. It reproduced the ordered result
digest of both references across all 100 lookups. Initial publication
and authority setup took 4.113 seconds with retained-topology readback.
Query p50 was 178.80 ms, p95 was 238.43 ms, and serial throughput was
5.21 lookups/s. The Python client peaked at 41,144 KiB RSS and the server
sampled at 527,072 KiB
RSS after the run, and the authority file occupied 892,928 bytes. The
server data directory remained approximately 517 MiB. The adapter fetches
bounded scoped topology and validates its digest and authority, which
adds work absent from the raw four-hop query. These are single local
runs and do not establish a production latency or capacity target.

```sh
python3 -B m8/benchmark_graph.py neo4j --nodes 1024 --samples 100 \
  --neo4j-port 17474 --neo4j-password-file /path/to/private/test-password
```

Fresh authenticated tests exercised exact publication replay, stale
revisions, scope isolation, retention of graph node identities, and
withholding after authority revocation. Removing a retained edge while
preserving its digest metadata causes exact publication retry to fail. After a fast server restart,
a fresh client and reopened SQLite authority retrieved the retained
five-node, four-edge observation under the same exact binding.
