#!/usr/bin/env python3
"""Synthetic, reproducible retrieval measurements; not an LLM quality benchmark."""
import argparse
import json
from pathlib import Path
import platform
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from code_graph.service import Service, byte_size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--files', type=int, default=200)
    parser.add_argument('--output', type=Path, help='Also write the measured JSON results to a file')
    args = parser.parse_args()
    if not 1 <= args.files <= 10000:
        parser.error('--files must be between 1 and 10000')
    with tempfile.TemporaryDirectory(prefix='code-graph-benchmark-') as folder:
        root = Path(folder)
        source_bytes = 0
        for index in range(args.files):
            source = (f'def persist_{index}(record):\n'
                      f'    """Persist records for tenant {index}."""\n'
                      '    return {"saved": record}\n\n'
                      f'class Service{index}:\n'
                      f'    """Billing workflow {index}."""\n'
                      '    def execute(self, record):\n'
                      f'        return persist_{index}(record)\n\n')
            source += '\n'.join(f'    def operation_{n}(self):\n        return {n}\n' for n in range(12))
            path = root / f'service_{index:05d}.py'
            path.write_text(source)
            source_bytes += len(source.encode())
        service = Service(root)
        start = time.perf_counter()
        build = service.build()
        build_seconds = time.perf_counter() - start
        start = time.perf_counter()
        unchanged = service.build()
        unchanged_seconds = time.perf_counter() - start
        changed = root / f'service_{args.files // 2:05d}.py'
        edit = '\n# Simulate an edit to one service.\n'
        changed.write_text(changed.read_text() + edit)
        source_bytes += len(edit.encode())
        start = time.perf_counter()
        incremental = service.build()
        incremental_seconds = time.perf_counter() - start
        start = time.perf_counter()
        forced = service.build(full=True)
        forced_seconds = time.perf_counter() - start
        target = f'Service{args.files // 2}.execute'
        start = time.perf_counter()
        context = service.context(target, max_bytes=6000)
        query_ms = (time.perf_counter() - start) * 1000
        payload_bytes = byte_size(context)
        found = any(n.get('qualified') == target for n in context['nodes'])
        result = {
            'fixture': 'synthetic Python billing services', 'python': platform.python_version(),
            'platform': platform.system(), 'files': args.files, 'source_bytes': source_bytes,
            'nodes': forced['nodes'], 'edges': forced['edges'], 'sqlite_bytes': forced['bytes'],
            'build_seconds': round(build_seconds, 3), 'query_ms_including_freshness': round(query_ms, 3),
            'full_build_seconds': round(build_seconds, 4),
            'unchanged_build_seconds': round(unchanged_seconds, 4),
            'incremental_build_seconds': round(incremental_seconds, 4),
            'forced_full_build_seconds': round(forced_seconds, 4),
            'unchanged_reused_files': unchanged['reused_files'],
            'incremental_parsed_files': incremental['parsed_files'],
            'incremental_reused_files': incremental['reused_files'],
            'forced_full_parsed_files': forced['parsed_files'],
            'payload_bytes': payload_bytes, 'max_bytes': 6000, 'expected_symbol_found': found,
            'truncated': context['truncated'],
            'whole_repository_bytes_to_payload_ratio': round(source_bytes / max(1, payload_bytes), 2),
            'baseline': 'all synthetic source bytes vs one JSON retrieval payload; not tokens or task accuracy',
        }
        serialized = json.dumps(result, indent=2) + '\n'
        print(serialized, end='')
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(serialized, encoding='utf-8')
        return 0 if found and payload_bytes <= 6000 and incremental['parsed_files'] == 1 and incremental['reused_files'] == args.files - 1 else 1


if __name__ == '__main__':
    raise SystemExit(main())
