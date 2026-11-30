"""CLI for both humans and agents; JSON output is the default."""
import argparse
import json
from pathlib import Path
import sys

from . import __version__, cache
from .project import CORPORA, CONFIG_NAME, DEFAULTS
from .service import Service
from .storage import compact


def parser():
    p = argparse.ArgumentParser(description='Local source maps and budgeted context for AI agents')
    p.add_argument('--version', action='version', version=__version__)
    p.add_argument('--root', default='.', help='Repository root; defaults to current directory')
    commands = p.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='Create an editable code-graph.json without overwriting')
    commands.add_parser('build', help='Extract and atomically publish a new generation')
    commands.add_parser('status', aliases=['verify'], help='Check freshness and coverage')
    commands.add_parser('serve', help='Start the MCP stdio server')
    commands.add_parser('cache', help='Inspect retained cache generations (no deletion)')
    map_parser = commands.add_parser('map', help='Small architecture inventory')
    map_parser.add_argument('--max-bytes', type=int, default=16000)
    for action in ('search', 'context', 'query'):
        command = commands.add_parser(action)
        command.add_argument('query')
        command.add_argument('--corpus', choices=CORPORA, default='all')
        command.add_argument('--path-prefix', default='')
        command.add_argument('--kind')
        command.add_argument('--limit', type=int, default=30)
        command.add_argument('--max-bytes', type=int, default=16000)
        command.add_argument('--budget-tokens', type=int)
        if action != 'search':
            command.add_argument('--depth', type=int, default=1)
            command.add_argument('--direction', choices=['both', 'incoming', 'outgoing'], default='both')
            command.add_argument('--no-source', action='store_false', dest='include_source')
            command.add_argument('--relations', nargs='+')
    read = commands.add_parser('read')
    read.add_argument('file'); read.add_argument('--line', type=int, default=1)
    read.add_argument('--end-line', type=int); read.add_argument('--max-bytes', type=int, default=16000)
    path = commands.add_parser('path')
    path.add_argument('source'); path.add_argument('target')
    path.add_argument('--directed', action='store_true'); path.add_argument('--max-bytes', type=int, default=16000)
    return p


def main(argv=None):
    args = vars(parser().parse_args(argv))
    root, action = args.pop('root'), args.pop('command')
    try:
        if action == 'serve':
            from .mcp import serve
            serve(root); return 0
        service = Service(root)
        if action == 'init':
            path = service.repository.root / CONFIG_NAME
            with path.open('x', encoding='utf-8') as stream:
                json.dump(DEFAULTS, stream, indent=2); stream.write('\n')
            result = {'created': CONFIG_NAME, 'next': 'Edit scope if needed, then code-graph build'}
        elif action == 'cache':
            result = {'generations': cache.generations(service.repository.cache_root()),
                      'retention': 'Published generations are retained. Remove unneeded cache only when no server/build is running.'}
        else:
            action = {'verify': 'status', 'query': 'context'}.get(action, action)
            result = getattr(service, action)(**args)
        print(compact(result))
        return 2 if result.get('state') in {'STALE', 'MISSING', 'DEGRADED'} else 0
    except Exception as exc:
        print(compact({'error': str(exc)}), file=sys.stderr)
        return 1
