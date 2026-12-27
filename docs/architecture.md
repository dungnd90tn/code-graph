# Architecture and limits

Code Graph is an independent implementation of a local code-index architecture: syntax extraction, SQLite/FTS search, content fingerprints, atomic generation publication, and reader leases. It ships no application-specific source, business configuration, or prebuilt private graphs.

```mermaid
flowchart LR
    Repo[Target repository] --> Discover[Scope and source hashes]
    Discover --> Parse[AST / tree-sitter / document extractor]
    Parse --> Resolve[Explicit syntax candidates]
    Resolve --> Stage[Staging SQLite generation]
    Stage --> Validate[Integrity and second source fingerprint]
    Validate --> Publish[Atomic current.json switch]
    Publish --> Query[Verified and leased reader]
    Query --> Rank[Exact match / FTS5 BM25 / nearby relations]
    Rank --> Budget[Deduplicated source and byte budget]
    Budget --> Clients[MCP agents / CLI]
```

![Incremental build and retrieval architecture](assets/architecture.svg)

## Code organization

- `project.py`: per-repository scope, Git/walk discovery, path checks, source/config/engine fingerprints, generation build and freshness.
- `cache.py`: POSIX build/reader leases, staging lifetime and atomic pointer replacement. It deletes its own failed staging data and applies conservative manager-owned retention after publication; current, pinned and leased generations are protected.
- `extract.py`: declarations, source ranges, pending references and global candidate resolution. Python uses AST; configured additional languages use tree-sitter lazily.
- `metadata.py`: document sections/vocabulary and basic, explicitly marked EF model hints.
- `storage.py`: normalized files/nodes/edges, indexed endpoints, FTS vocabulary, ranking, traversal and shortest paths.
- `service.py`: shared retrieval semantics, source excerpts, filters, and complete-payload budgeting.
- `mcp.py` and `cli.py`: client adapters; both use the same service.

## Storage

Each generation contains one `graph.sqlite` database. File paths/corpora are normalized through integer file IDs; edge endpoint indexes avoid loading a complete JSON graph for traversal. Node metadata and ambiguous candidate IDs remain JSON fields. FTS5 stores label/path/vocabulary fields, including split camelCase and snake_case words. Schema 2 adds an `extraction_cache` table with zlib-compressed per-file declaration/edge/pending-reference fragments, keyed by source hash and parser identity. Schema 1 remains readable and migrates by rebuilding. The query graph favors inspectability over specialized binary compression. It differs from implementations that publish a separate database for each corpus; all corpora here share one atomic snapshot and may have cross-corpus syntax edges.

The cache is derived data. Node IDs hash file, declaration kind, qualified name and source line; edits that move declarations can change IDs. IDs are suitable for navigation inside a generation, not permanent external references across refactors.

## Incremental extraction

The previous generation is leased during a rebuild. For each selected file, matching content hash, parser identity and corpus permit reusing its extraction fragment. Parser identity covers extraction/document code, Python AST version and installed grammar package versions. Added or changed files parse again; removed files are omitted. Candidate resolution runs over the combined current declarations and pending references, then EF hints are recomputed. Resolved/external edges from the previous graph are never reused blindly.

A completely unchanged build preserves the existing generation. `--full` bypasses all fragment reuse. Every changed build still writes a complete SQLite database, checks integrity, and verifies source/configuration/parser identity again before publication. This optimizes parsing CPU, not all indexing or filesystem I/O.

## Watcher

`watch` polls source content and parser/engine identity at a configurable interval, debounces rapid edits, and emits JSON events. It builds immediately on startup if needed. Invalid syntax preserves the active generation and waits for another edit; transient scan and busy-lock errors retry. The watcher is foreground, exits on Ctrl+C, and installs no service. The same build lease coordinates multiple watcher/CLI/MCP processes.

## Retention

Each new managed generation has a marker recording its manager identity, state and publication time. Default retention keeps current and the latest managed backup. Cleanup takes the build lock and exclusive lifecycle lock, verifies retained database health, and removes only unprotected generations owned by this manager with recognized regular files. Active reader leases are tested nonblockingly; those generations remain intact. Pins, minimum age, unknown files, symlinks, legacy/unmarked and foreign-manager generations are preserved. Dry runs never delete; explicit CLI apply and post-publication automatic retention use the same checks. Cleanup failures are reported as deferred retention without undoing a published graph.

Root manager/pin/retention metadata and stable lock inodes are kept outside generation directories. Direct SQLite connections that bypass the repository reader do not acquire plugin leases and need external coordination.

## Registration evidence

`links.py` collects literal paths, topics, handler references and DI registrations
from parsed nodes. Each extraction fragment keeps only the original facts.
The global pass joins those facts on every changed build, including when only
a subscriber or registration changes. A route or consumer node carries the
registration location. Its incoming edge cites the request or publish site.
`binds` connects service types and `dispatches` connects their same-name methods.
Multiple matches produce a terminal candidate list. The graph does not observe
a running application or contact a service.

## Import evidence

`imports.py` indexes file-local aliases, package declarations and explicit exports after merging fragments. Resolution distinguishes an absent binding (normal symbol lookup) from a recognized binding with no indexed target (unresolved). A unique match produces `import_candidate`. Named ES re-exports use a visited set to stop cycles. This pass never loads project modules or consults installed packages.

## Call flow

The CLI `flow` command and MCP `graph_flow` use the same leased snapshot. The
entry must resolve to a unique symbol or ID. A type entry expands its members
once. Breadth-first traversal then follows calls, construction and rendering
edges in the requested direction. It also follows integration hints unless disabled. Each node is queued once, so cycles retain
their edges without repeated expansion. Unresolved targets are terminal.
The result carries call-site and declaration locations without source bodies.
Use `graph_read` to inspect the specific branches that matter.

## Retrieval

Search checks exact IDs, labels and qualified names, then uses weighted FTS5 BM25 with lexical OR/prefix terms. External references are hidden from default symbol search, but can be requested with `kind: external`. An exact symbol becomes a preferred context seed. Broad queries start with at most eight seeds. Context defaults to one hop; allowed depth is 0–3, displayed nodes 1–200.

Semantic edges decay less than containment edges. External nodes follow concrete declarations. Traversal has explicit node/edge caps; clipped traversals set `traversal_truncated`. A path can contain `contains` edges and must not be interpreted as a call chain. Use directed traversal and relation filters when the distinction matters.

Source windows start near the matched declaration, use its end line, and initially cap at 40 lines. Overlapping source lines are emitted once. Byte budgeting prioritizes a useful seed and source excerpt while removing lower-ranked nodes/edges and shortening snippets. Returned edges always have both endpoints in the returned node set. The JSON budget includes metadata and Unicode byte length; the surrounding MCP JSON-RPC/content wrapper is not included. There is one content block per tool result, without a duplicate structured representation.

## Consistency

A build fingerprints selected files, extracts without running project code, creates the SQLite staging database, checks database integrity, and rechecks source membership/content and engine/config identity. Only then does it atomically replace `current.json`. Syntax failures and concurrent edits leave the active pointer unchanged. Reader leases keep the chosen generation pinned while a new build publishes. Builds serialize with a nonblocking exclusive lease.

Every query checks source hashes and SQLite health; reads check the requested file's fingerprint again. This is a point-in-time check, not a filesystem transaction or a defense against hostile concurrent writes. There is no automatic stale-serving mode. Incomplete or unsupported syntax is reported through errors or explicit coverage. Unsupported languages may remain file-level evidence.

## Current tradeoffs

Full source hashing on each request and full SQLite publication after a source change can be expensive in large monorepos. Extraction reuse reduces parse work, while the polling watcher also hashes source content. Legacy/pinned/active-reader generations can exceed the retention quota. Other current boundaries: no compiler binding, embedding ranking, installed background daemon, package resolution, runtime route binding, binary document parsing, or tokenizer-specific counters.

Potential extensions should preserve source citations, explicit ambiguity, bounded output and refusal to silently publish incomplete extraction. Useful community work includes real-repository retrieval evaluations, new language adapters, incremental SQLite updates, filesystem event adapters, and tokenizer-specific counters.
