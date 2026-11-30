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

## Code organization

- `project.py`: per-repository scope, Git/walk discovery, path checks, source/config/engine fingerprints, generation build and freshness.
- `cache.py`: POSIX build/reader leases, staging lifetime and atomic pointer replacement. It deletes only staging created by the current failed operation; published generations are retained.
- `extract.py`: declarations, source ranges, pending references and global candidate resolution. Python uses AST; configured additional languages use tree-sitter lazily.
- `metadata.py`: document sections/vocabulary and basic, explicitly marked EF model hints.
- `storage.py`: normalized files/nodes/edges, indexed endpoints, FTS vocabulary, ranking, traversal and shortest paths.
- `service.py`: shared retrieval semantics, source excerpts, filters, and complete-payload budgeting.
- `mcp.py` and `cli.py`: client adapters; both use the same service.

## Storage

Each generation contains one `graph.sqlite` database. File paths/corpora are normalized through integer file IDs; edge endpoint indexes avoid loading a complete JSON graph for traversal. Node metadata and ambiguous candidate IDs remain JSON fields. FTS5 stores label/path/vocabulary fields, including split camelCase and snake_case words. This v0.1 schema favors inspectability and extension over specialized binary compression. It differs from implementations that publish a separate database for each corpus; all corpora here share one atomic snapshot and may have cross-corpus syntax edges.

The cache is derived data. Node IDs hash file, declaration kind, qualified name and source line; edits that move declarations can change IDs. IDs are suitable for navigation inside a generation, not permanent external references across refactors.

## Retrieval

Search checks exact IDs, labels and qualified names, then uses weighted FTS5 BM25 with lexical OR/prefix terms. External references are hidden from default symbol search, but can be requested with `kind: external`. An exact symbol becomes a preferred context seed. Broad queries start with at most eight seeds. Context defaults to one hop; allowed depth is 0–3, displayed nodes 1–200.

Semantic edges decay less than containment edges. External nodes follow concrete declarations. Traversal has explicit node/edge caps; clipped traversals set `traversal_truncated`. A path can contain `contains` edges and must not be interpreted as a call chain. Use directed traversal and relation filters when the distinction matters.

Source windows start near the matched declaration, use its end line, and initially cap at 40 lines. Overlapping source lines are emitted once. Byte budgeting prioritizes a useful seed and source excerpt while removing lower-ranked nodes/edges and shortening snippets. Returned edges always have both endpoints in the returned node set. The JSON budget includes metadata and Unicode byte length; the surrounding MCP JSON-RPC/content wrapper is not included. There is one content block per tool result, without a duplicate structured representation.

## Consistency

A build fingerprints selected files, extracts without running project code, creates the SQLite staging database, checks database integrity, and rechecks source membership/content and engine/config identity. Only then does it atomically replace `current.json`. Syntax failures and concurrent edits leave the active pointer unchanged. Reader leases keep the chosen generation pinned while a new build publishes. Builds serialize with a nonblocking exclusive lease.

Every query checks source hashes and SQLite health; reads check the requested file's fingerprint again. This is a point-in-time check, not a filesystem transaction or a defense against hostile concurrent writes. There is no automatic stale-serving mode. Incomplete or unsupported syntax is reported through errors or explicit coverage. Unsupported languages may remain file-level evidence.

## Current tradeoffs

Full source hashing on each request and full extraction on rebuild can be expensive in large monorepos. Published generations accumulate until the operator clears the derived cache while servers/builds are stopped. Other current boundaries: no compiler binding, embedding ranking, incremental parse cache, background watchers, package resolution, HTTP graph inference, binary documents, or automatic retention.

Potential extensions should preserve source citations, explicit ambiguity, bounded output and refusal to silently publish incomplete extraction. Useful community work includes real-repository retrieval evaluations, new language adapters, incremental extraction, tokenizer-specific counters and lease-aware retention.
