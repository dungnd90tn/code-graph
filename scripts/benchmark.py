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
        target = f'Service{args.files // 2}.execute'
        start = time.perf_counter()
        context = service.context(target, max_bytes=6000)
        query_ms = (time.perf_counter() - start) * 1000
        payload_bytes = byte_size(context)
        found = any(n.get('qualified') == target for n in context['nodes'])
        print(json.dumps({
            'fixture': 'synthetic Python billing services', 'python': platform.python_version(),
            'platform': platform.system(), 'files': args.files, 'source_bytes': source_bytes,
            'nodes': build['nodes'], 'edges': build['edges'], 'sqlite_bytes': build['bytes'],
            'build_seconds': round(build_seconds, 3), 'query_ms_including_freshness': round(query_ms, 3),
            'payload_bytes': payload_bytes, 'max_bytes': 6000, 'expected_symbol_found': found,
            'truncated': context['truncated'],
            'whole_repository_bytes_to_payload_ratio': round(source_bytes / max(1, payload_bytes), 2),
            'baseline': 'all synthetic source bytes vs one JSON retrieval payload; not tokens or task accuracy',
        }, indent=2))
        return 0 if found and payload_bytes <= 6000 else 1


if __name__ == '__main__':
    raise SystemExit(main())
