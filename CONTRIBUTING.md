# Contributing

Install the checkout and parser extras in a virtual environment, then run:

```sh
python -m pip install -e '.[parsers]'
python -m unittest discover -s tests -v
python scripts/benchmark.py --files 200 --output /tmp/code-graph-benchmark.json
python scripts/render_benchmark.py /tmp/code-graph-benchmark.json /tmp/code-graph-benchmark.svg
```

Please include a small source fixture or reproducible command for extraction/ranking bugs. Describe the expected symbol, relationship, path and source line. Use synthetic or public source in reports. Performance reports should include repository size, indexed bytes, Python version, machine, build duration, query duration and response size; token reduction claims need a named baseline and tokenizer.

For parser contributions, extend `extract.py`, file suffix discovery and language coverage documentation together. Cover source ranges, nested declarations, ambiguous targets, parse failures and call-site evidence. Resolution must remain explicit: syntax candidates are not compiler/runtime proof. For lifecycle changes, verify incremental/full graph equivalence, global resolution after additions/deletions, watcher retry/debounce, and retention protection for readers/pins/unknown files. For retrieval changes, test ranking with competing declarations, output budgets, Unicode, source deduplication, and valid edge endpoints. Changes to the storage schema must increment its version and either migrate existing caches during rebuild or refuse incompatible reads with a rebuild message.

Keep graph/source processing local. Do not execute target-project code to infer a graph. Keep generated `.code-graph/`, virtual environments and build outputs outside version control.

## Preparing a release

1. Run the test suite with the parser extras and review the benchmark output.
2. Build wheel/source archives and install the wheel into a clean virtual environment. Verify `code-graph --version` and an MCP initialize/tools exchange.
3. Validate `.claude-plugin/plugin.json`, `.mcp.json`, and the skill frontmatter; test the documented invocation on a target outside the plugin checkout.
4. Keep the package version, `__version__`, and plugin version consistent.
5. Review the archive inventory for generated or private artifacts. Publish/tag only from an authorized maintainer account. The initial checkout does not assume a repository URL, package-name reservation or registry credentials.

Contributions are provided under the repository's MIT license.
