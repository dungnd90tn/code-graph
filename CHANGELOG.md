# Changelog

## Unreleased

- Trace Rust grouped imports, PHP namespace aliases, Swift module paths, Ruby and Bash local loads, and Vue/Svelte component aliases. Scope Go receiver methods by directory and honor explicit SQL schemas.

- Narrow call targets using explicit imports in Python, JavaScript, TypeScript, Java, Kotlin, Go and C#. Recompute targets on incremental builds.
- Add optional compact rows to `flow --compact` and MCP `graph_flow` with shared paths, node IDs and source locations.

- Add source-cited DI, override, HTTP, messaging and reflection hints to flow.
  Use `flow --no-hints` for direct traversal and `path --relations` for a
  filtered shortest path with ordered call sites.

- Add CLI `flow` and MCP `graph_flow` for bounded caller and dependency traces.
- Extract declarations and calls in Go, Rust, Java, Kotlin, Swift, PHP, Ruby,
  Bash and embedded Vue/Svelte/Razor blocks. Add SQL routine and table hints.
- Separate language families during resolution and use simple typed receivers
  to distinguish methods with the same name.

- Index C/C++ declarations, definitions, inheritance, calls and includes with
  Tree-sitter. Add VC11 compatibility, configurable code pages and include
  directories, and a [worked example](docs/cpp.md).

- Add English/Vietnamese query guides, runnable payment examples, CLI/MCP recipes,
  response interpretation, filters, ambiguity and context-budget guidance.
- Exercise the documented query recipes against the shipped demo in CI tests.
- Pin macOS CI to `macos-15`, bound matrix concurrency to two, disable fail-fast,
  and run only for pull requests targeting `main` and pushes/merges to `main`,
  without removing Python/OS coverage.

## 0.2.0 — 2026-11-30

- Reuse compressed per-file extraction fragments when source, corpus and parser identity match; resolve all syntax relationships again against the current declarations. Report parsed/reused/removed counts and preserve the generation on unchanged builds.
- Add `build --full` and MCP `graph_build`'s `full` argument. Schema 1 caches migrate on rebuild; schema 2 stores reusable extraction fragments.
- Add foreground `watch` with polling, debounce, JSON events, syntax-error recovery and transient scan/lock retry.
- Add manager-owned automatic retention (current plus latest backup by default), pin/unpin, minimum age, configurable policy and dry-run/apply pruning. Protect plugin readers, unknown files and legacy/foreign generations.
- Add original accessible SVG branding, architecture and source-evidence graphics in both READMEs; add reproducible measured benchmark JSON and SVG rendering.
- Extend lifecycle, incremental equivalence, watcher and MCP regression tests; include Python 3.14 in the CI matrix.

## 0.1.0 — 2026-11-30

- Initial local SQLite/FTS5 code graph, AST/tree-sitter extraction, source fingerprints and atomic generation publication.
- CLI, seven MCP tools, agent skill, bounded context/source retrieval and explicit ambiguous syntax candidates.
- MIT license, English/Vietnamese documentation, integration examples, packaging and CI.
