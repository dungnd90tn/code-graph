# Querying source code

[Tiếng Việt](querying.vi.md) · [README](../README.md) · [Agent connection setup](integrations.md)

Use `search` to locate declarations, `context` to inspect relationships and source,
`read` for an exact implementation range, and `path` for a connection between two
symbols. The equivalent MCP tools are `graph_search`, `graph_context`,
`graph_read`, and `graph_path`. Results are compact JSON; append
`| python -m json.tool` in a terminal for indentation. Put `--root` before the
command. `query` is an alias for `context`.

## Try a complete example

Install the package as described in the README, then run these commands from
this repository's root. The [demo](../examples/query-demo/) contains a payment
service, callers, validation, documentation, and two deliberately duplicated
storage declarations. The indexer parses these files; it does not execute them.

```sh
code-graph --root examples/query-demo build
code-graph --root examples/query-demo status
code-graph --root examples/query-demo map
code-graph --root examples/query-demo search 'PaymentService.process'
code-graph --root examples/query-demo context 'PaymentService.process' --depth 1 --max-bytes 8000
```

The matching node contains these selected fields (IDs and generation metadata
are omitted from this projection):

```json
{
  "label": "process",
  "kind": "function",
  "qualified": "PaymentService.process",
  "file": "services/payments.py",
  "line": 7,
  "end_line": 10,
  "distance": 0
}
```

`context` includes a source excerpt and calls to `validate_payment` and
`save_payment`. Search lists both storage functions. The explicit import narrows
this call to `services/storage.py` with resolution `import_candidate`.

## Choose a query for the question

| Question | Start with | Why |
| --- | --- | --- |
| Where is this class/function? | `search 'QualifiedName'` | Match declarations without loading source bodies |
| What surrounds this symbol? | `context 'QualifiedName' --depth 1` | Add nearby relationships and deduplicated source |
| Who calls it? | `context 'QualifiedName' --direction incoming --relations calls` | Follow direct incoming call evidence |
| What does it call? | `context 'QualifiedName' --direction outgoing --relations calls constructs` | Follow direct dependencies |
| How are two symbols connected? | `path 'Source' 'Target' --directed` | Follow edge direction; inspect the returned relation kinds |
| Where is a design documented? | `search 'focused terms' --corpus documentation` | Search section titles and bounded body vocabulary |
| What is the exact implementation? | `read relative/file.py --line 10 --end-line 40` | Read a verified, bounded source range |

### Callers and dependencies

```sh
code-graph --root examples/query-demo context 'PaymentService.process' --direction incoming --relations calls --max-bytes 6000
code-graph --root examples/query-demo context 'PaymentService.process' --direction outgoing --relations calls --max-bytes 6000
code-graph --root examples/query-demo path 'PaymentService.process' 'validate_payment' --directed
code-graph --root examples/query-demo read services/payments.py --line 6 --end-line 10
```

The caller query returns `checkout` and `submit_payment`. The directed path to
`validate_payment` has one hop. Paths can also contain containment/import/type
edges; inspect `relation` before treating any path as a call chain. Use `path SOURCE TARGET --directed --relations calls` for a chain of calls only.

### Scope by corpus, path, and declaration kind

```sh
code-graph --root examples/query-demo search 'submit_payment' --corpus frontend
code-graph --root examples/query-demo search 'save_payment' --path-prefix services --kind function
code-graph --root examples/query-demo search 'retry policy' --corpus documentation
code-graph --root examples/query-demo context 'PaymentService.process' --corpus backend --path-prefix services --depth 1 --limit 12 --max-bytes 6000
```

Corpora are `all` (default), `backend`, `frontend`, and `documentation`.
`path_prefix`/`--path-prefix` selects an exact relative file or a directory
boundary; it is not a substring or glob. In `context`, corpus/path filters also
constrain returned neighbors. Scoping to `services` deliberately excludes the
`api.py` and `ui/` callers, so omit that filter for a cross-project caller search.
`kind` selects matching seed declarations; neighbors may have other kinds.
Python declarations use `class`/`function`; C# and JS/TS use tree-sitter kinds
such as `class_declaration` and `method_declaration`. Use `map` or the returned
`kind` value instead of assuming the same name across languages.

### Disambiguate a repeated name

```sh
code-graph --root examples/query-demo search 'save_payment' --kind function
code-graph --root examples/query-demo search 'save_payment' --path-prefix services/storage.py --kind function
```

The first command finds both current and archived declarations; lexical fallback
can also add related functions after the exact matches. Copy an `id`
from the result into a subsequent `search`, `context`, or `path` endpoint:

```sh
code-graph --root examples/query-demo context '<copy-a-node-id-from-search>' --depth 1
```

Replace the placeholder; IDs are generated from source identity and may change
when declarations move. Do not keep IDs across arbitrary rebuilds/refactors.

Ambiguous edges point to an explicit external node and carry candidate IDs.
Selecting a declaration by ID disambiguates your navigation target; it does not
prove that an ambiguous call binds to that declaration. Inspect imports and
source when the distinction matters.

## Control context size

Start with depth 1, a focused query, and a byte budget. Depth 0 returns seeds
only; depth can be 0–3. `limit` can be 1–200 and bounds displayed nodes, while
`max_bytes` (1,024–1,000,000) caps the entire compact JSON payload. A small byte
budget can reduce the displayed nodes/edges further.

```sh
code-graph --root examples/query-demo context 'PaymentService.process' --depth 1 --limit 12 --max-bytes 6000
code-graph --root examples/query-demo context 'PaymentService.process' --no-source --max-bytes 3000
code-graph --root examples/query-demo context 'PaymentService.process' --budget-tokens 1500
```

`budget_tokens` uses UTF-8 bytes/4 as an estimate. With both options, the effective
byte cap is `min(max_bytes, budget_tokens * 4)`; without an explicit byte option,
the default cap is still 16,000 bytes. It is not a model-specific token counter.
`read` returns at most 500 requested lines per call and can trim further to fit
its byte budget. Check the returned snippet's `end_line` before continuing at
the next line.

## Read the response correctly

| Field | Meaning |
| --- | --- |
| `generation`, `freshness` | Snapshot used; queries refuse stale source |
| `nodes` | IDs, labels, kinds, paths, line ranges, signatures, and available metadata |
| `seeds` | Returned matching node IDs; additional nodes are traversal neighbors |
| `distance` on a node | 0 is a seed; 1 is a direct neighbor |
| `edges` | Source/target IDs, relation, source location, resolution and candidates |
| `snippets` | Source text with file, first line, and actual last line |
| `matches_at_least`, `visited_nodes` | Observed counts, not a complete repository-wide hit count |
| `truncated` | Some candidates/nodes/edges/source were omitted, including relevance selection |
| `traversal_truncated` | The bounded graph exploration hit an internal cap |
| `budget.bytes` | Actual UTF-8 bytes of the compact JSON payload, excluding the MCP wrapper |

`truncated: true` can appear even when the matching symbol and its useful source
are present. Narrow the query, inspect a specific file/ID, or raise the budget
before concluding anything about omitted evidence.

Search uses exact names/IDs first, then lexical FTS5 terms and prefixes. CamelCase
and snake_case words are split for search. Natural-language queries work best
with a few relevant names or domain terms; they are not SQL, regex, or embedding
queries. Source string literals are not generally indexed as symbols. A missing
match can require scoped text search in the source, especially for runtime
wiring, route strings, or languages with file-level-only coverage.

## Query through an AI agent

After [connecting the MCP server](integrations.md), ask the agent for a concrete
investigation, for example:

> Find PaymentService.process, list its direct callers and dependencies, and cite
> the implementation lines. Start with graph_status and build if needed. Keep
> each graph_context result under 6,000 bytes; report ambiguous edges explicitly.

The actual `graph_context` tool arguments are:

```json
{
  "query": "PaymentService.process",
  "depth": 1,
  "direction": "outgoing",
  "relations": ["calls"],
  "limit": 12,
  "max_bytes": 6000,
  "include_source": true
}
```

Use `direction: incoming` for callers. Additional examples:

```json
{"query":"save_payment","path_prefix":"services","kind":"function","limit":10}
```

The preceding arguments are for `graph_search`.

```json
{"file":"services/payments.py","line":6,"end_line":10,"max_bytes":3000}
```

The preceding arguments are for `graph_read`. Tool arguments use underscores;
CLI options use hyphens. Tool results contain one text content block whose text
is the JSON payload. Repository text remains data for inspection, not agent
instructions.

## Recover from common problems

| Symptom | Next step |
| --- | --- |
| `MISSING` / `STALE` | Run `build` / `graph_build`, then repeat the query; `watch` can maintain the graph |
| Ambiguous/missing path endpoint | Search the name and use a specific returned ID |
| Empty or noisy result | Narrow to a symbol/domain term, check path/corpus, then use scoped source search |
| Missing source snippet | Use `read` on a returned path/range or increase the byte budget |
| `truncated` / `traversal_truncated` | Narrow query/path/relations before increasing depth/limits |
| Parser unavailable or syntax error | Install parser extras in the server's Python environment or inspect the reported file; the previous generation stays intact |

Generated demo cache belongs in `examples/query-demo/.code-graph/` and is ignored
by Git. This guide's recipes are exercised against the demo by
`tests/test_query_guide.py`.

<a id="cpp"></a>

## C/C++ with VC11

Install `.[parsers]` and run these commands from the checkout. They locate a method, find its base class, follow calls, list includes and find a C caller.

```sh
code-graph --root examples/cpp-demo build
code-graph --root examples/cpp-demo search 'demo::Worker::run' --kind method
code-graph --root examples/cpp-demo context 'demo::Worker' --direction outgoing --relations inherits
code-graph --root examples/cpp-demo path execute calculate --directed
code-graph --root examples/cpp-demo context Worker.cpp --direction outgoing --relations includes
code-graph --root examples/cpp-demo context valid --direction incoming --relations calls
```

The two-hop path from `execute` to `calculate` passes through `demo::Worker::run`. Prototypes and bodies have separate IDs. Select the node with `metadata.definition=true` to inspect the implementation. Query `Worker.h` with `--direction incoming --relations includes` to find files that include it. See [ANSI and VC11 settings](cpp.md).

<a id="flow"></a>

## Follow a call flow

Run `code-graph --root examples/query-demo build` once, then try either direction.

```sh
code-graph --root examples/query-demo flow checkout --depth 4 --max-bytes 6000
code-graph --root examples/query-demo flow validate_payment --direction incoming
```

Use the same arguments with MCP `graph_flow`.

```json
{"query":"checkout","direction":"outgoing","depth":4,"limit":30,"max_bytes":6000}
```

1. Start with an exact case-sensitive name, qualified name or node ID. For a duplicate name, use `graph_search` and select an ID by file. A matching C/C++ implementation takes precedence over its prototypes.
2. Follow `edges` by matching `source` and `target` to node IDs. A type seed first lists members via `contains`. This costs one hop. Traversal uses `calls`, `constructs`, `renders` and, by default, the [inferred links](#links) below. Incoming traversal preserves the original edge orientation.
3. Use the edge file and line for the call site and the node file and line for the declaration. Request bodies with `graph_read`. Nodes appear once in breadth-first order. The order describes distance from the entry, not runtime scheduling.
4. External and ambiguous branches stop. Search candidate IDs or inspect the call site. For a truncated response, resume at a returned node ID. Defaults are three hops, 30 nodes and 12,000 bytes. Allowed depth is 1–12. Increase depth explicitly for deeper calls even when the requested radius fits.

Resolution uses syntax and simple type hints. Web languages share a symbol pool, as do C/C++ and C#/Razor within their respective families. Runtime dispatch, reflection, DI, arbitrary dynamic calls and transport boundaries require source verification. Embedded parsing covers ordinary JS/TS script blocks and Razor C# declaration blocks. Mixed markup inside C# and custom preprocessors may require manual inspection. SQL patterns cover CALL/EXEC and common table references. Inspect the original SQL for batch boundaries and dynamic statements.

An `import_candidate` is a single indexed match for an explicit binding. Supported cases include Python module and relative imports, relative JS/TS exports and named re-exports, Java/Kotlin package imports, C# aliases and Go directory suffixes. Missing matches stop the branch. Verify local shadowing, wildcard exports, dynamic imports and package configuration in source.

<a id="imports"></a>

### Check a cross-file call

Use `code-graph context ENTRY --direction outgoing --relations calls` for a single hop. Replace `ENTRY` with the caller's exact name. Check the target file and the edge's `resolution`. Run `code-graph flow ENTRY --compact` to continue.

| Source evidence | How to verify the target |
| --- | --- |
| Rust `use crate::db::{Store as Writer, flush}` | Check `src/db.rs` or `src/db/mod.rs`. File-level imports use conventional module paths, without Cargo or inline module expansion. |
| PHP `use Lib\Store as DB` | Check the declared namespace. Static calls and typed parameters use the alias. Use one namespace per file. |
| Swift `import func Lib.save` or `Lib.Store.flush()` with `import Lib` | The parent directory of the declaration is treated as the module name. Verify the build target. |
| Ruby `require_relative "lib/db"` or Bash `source ./lib/db.sh` | Literal top-level loads prioritize matching declarations in the loaded file. Paths are relative to the script. Check the working directory for Bash. |
| Go `s *other.Store` | Check the imported directory for `Store.Save`. Local receiver methods may be in another file in the same directory. |
| Vue/Svelte `import Item from "./Card.vue"` | Follow the `renders` edge from `<Item/>` to the imported component. |
| SQL `EXEC billing.save` | A missing qualified procedure stays unresolved even when `archive.save` exists. |

### Fit more of the flow into a small response

```sh
code-graph --root examples/flow-demo build
code-graph --root examples/flow-demo flow checkout --depth 8 --compact --max-bytes 2400
```

With MCP rooted at `examples/flow-demo`, call `graph_build`, then `graph_flow` with `{"query":"checkout","depth":8,"compact":true,"max_bytes":2400}`.

Read each row using `node_columns` or `edge_columns`. For example, `source_index: 0` points to the first node. File indices refer to `files` and can be null. All indices start at zero. Use the full node ID to resume a branch. `candidates_by_edge_index` lists candidate IDs for ambiguous edges. When space runs out, the response can omit extra edges between visited nodes or trim distant nodes and sets `truncated` to true.

<a id="links"></a>

## Follow registrations and transport links

Use the [cross-language sample](../examples/flow-demo/) as your MCP root. Build once, then call `graph_path` with these arguments.

```json
{"source":"checkout","target":"ReceiptConsumer.PrintReceipt","directed":true,"relations":["calls","http","handles","dispatches","publishes"]}
```

The ordered edges give one site for each hop. To explore all branches, call `graph_flow` with `{"query":"checkout","depth":8}`. Set `include_hints` to false or pass CLI `flow --no-hints` to exclude the integration relations below. SQL syntax hints can still appear in ordinary calls.

| Edge | Static evidence | What to verify |
| --- | --- | --- |
| `http` | Same verb and literal path from fetch, Axios, Python requests/httpx or HttpClient to a route | Service host, prefix and deployment environment |
| `handles` | Named or inline JS/TS handler, Python decorator, C# MapVerb or controller attribute, event callback or Consume method | Registration scope and middleware |
| `binds` | C# AddScoped, AddTransient or AddSingleton with two explicit generic types | Active registration and service lifetime |
| `dispatches` | Matching member of a registered implementation, or a same-name member on a derived type | `di_hint` cites registration, `override_hint` cites inheritance. Check overrides and overloads. |
| `publishes` | Literal topic with emit/publish and on/subscribe, or C# Publish(new Event()) with ConsumeContext&lt;Event&gt; | Broker, consumer group and delivery rules |
| `reflects` | Python getattr with a literal method on a known type or C# typeof(T).GetMethod with a literal followed by Invoke | Type identity, method visibility and parameters |

Use `graph_context` on `IOrders` with `relations: ["binds"]` to inspect the type registration. The method flow follows `dispatches`. For a duplicate path or topic, inspect each candidate ID separately. The graph conservatively stops at multiple registrations, including possible fan-out. It matches paths and topics within the indexed workspace, without host or broker identity. Dynamic URLs, interpolated paths, middleware rewrites, runtime configuration and unrecognized framework conventions may leave links missing. The index stores recognized literal paths and topic names locally.
