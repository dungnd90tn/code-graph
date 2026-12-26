"""CLI for both humans and agents; JSON output is the default."""
import argparse
import json
from pathlib import Path
import sys

from . import __version__, cache
from .project import CORPORA, CONFIG_NAME, DEFAULTS
from .service import Service, coverage_summary
from .storage import compact


def parser():
    p = argparse.ArgumentParser(description='Local source maps and budgeted context for AI agents')
    p.add_argument('--version', action='version', version=__version__)
    p.add_argument('--root', default='.', help='Repository root; defaults to current directory')
    commands = p.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='Create an editable code-graph.json without overwriting')
    build = commands.add_parser('build', help='Incrementally extract and atomically publish a generation')
    build.add_argument('--full', action='store_true', help='Reparse every file')
    commands.add_parser('status', aliases=['verify'], help='Check freshness and coverage')
    commands.add_parser('serve', help='Start the MCP stdio server')
    watch = commands.add_parser('watch', help='Poll changes and incrementally rebuild after a quiet period')
    watch.add_argument('--interval', type=float, default=1.0)
    watch.add_argument('--debounce', type=float, default=0.5)
    watch.add_argument('--once', action='store_true', help='Check/build once and exit')
    maintenance = commands.add_parser('cache', help='Inspect cache, configure retention, pin and prune')
    actions = maintenance.add_subparsers(dest='cache_command')
    actions.add_parser('status')
    configure = actions.add_parser('config')
    configure.add_argument('--keep', type=int)
    configure.add_argument('--auto-prune', choices=['on', 'off'])
    configure.add_argument('--min-age-seconds', type=int)
    prune = actions.add_parser('prune', help='Preview eligible generations; --apply deletes them')
    prune.add_argument('--keep', type=int)
    prune.add_argument('--apply', action='store_true')
    pin = actions.add_parser('pin')
    pin.add_argument('generation')
    pin.add_argument('--reason', default='')
    unpin = actions.add_parser('unpin')
    unpin.add_argument('generation')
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
    flow = commands.add_parser('flow', help='Trace direct and transitive callers or dependencies')
    flow.add_argument('query')
    flow.add_argument('--direction', choices=['incoming', 'outgoing'], default='outgoing')
    flow.add_argument('--compact', action='store_true', help='Use indexed rows to fit more hops within the byte limit')
    flow.add_argument('--no-hints', dest='include_hints', action='store_false',
                      help='Exclude dispatch, reflection, HTTP and messaging links')
    flow.add_argument('--depth', type=int, default=3)
    flow.add_argument('--limit', type=int, default=30)
    flow.add_argument('--max-bytes', type=int, default=12000)
    read = commands.add_parser('read')
    read.add_argument('file'); read.add_argument('--line', type=int, default=1)
    read.add_argument('--end-line', type=int); read.add_argument('--max-bytes', type=int, default=16000)
    path = commands.add_parser('path')
    path.add_argument('--relations', nargs='+', help='Restrict each path hop to these relations')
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
        if action == 'watch':
            once = args.pop('once')
            for event in service.repository.watch(**args, max_cycles=1 if once else None):
                if 'coverage' in event:
                    event['coverage'] = coverage_summary(event['coverage'])
                print(compact(event), flush=True)
            return 1 if event.get('event') in {'build_error', 'scan_error'} else 0
        if action == 'init':
            path = service.repository.root / CONFIG_NAME
            with path.open('x', encoding='utf-8') as stream:
                json.dump(DEFAULTS, stream, indent=2); stream.write('\n')
            result = {'created': CONFIG_NAME, 'next': 'Edit scope if needed, then code-graph build'}
        elif action == 'cache':
            root = service.repository.cache_root()
            cache_action = args.pop('cache_command') or 'status'
            if cache_action == 'status':
                result = cache.inventory(root)
            elif cache_action == 'config':
                changes = {k: v for k, v in args.items() if v is not None}
                if 'auto_prune' in changes:
                    changes['auto_prune'] = changes['auto_prune'] == 'on'
                result = cache.configure(root, **changes) if changes else cache.policy(root)
            elif cache_action == 'prune':
                result = cache.prune(root, **args)
            else:
                result = cache.set_pin(root, args['generation'], cache_action == 'pin', args.get('reason', ''))
        else:
            action = {'verify': 'status', 'query': 'context'}.get(action, action)
            result = getattr(service, action)(**args)
        print(compact(result))
        return 2 if result.get('state') in {'STALE', 'MISSING', 'DEGRADED'} else 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(compact({'error': str(exc)}), file=sys.stderr)
        return 1
