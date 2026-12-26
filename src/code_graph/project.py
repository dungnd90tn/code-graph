"""Repository discovery and generation publication, independent of agent clients."""
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from fnmatch import fnmatch
import hashlib
import json
import importlib.metadata
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
import time

from . import cache, languages, metadata, native, storage
from .extract import CODE_SUFFIXES, DOC_SUFFIXES, Extractor

CORPORA = ('all', 'backend', 'frontend', 'documentation')
CONFIG_NAME = 'code-graph.json'
DEFAULTS = {
    'schema_version': 1,
    'include': ['.'],
    'exclude': ['**/*.min.js', '**/*.min.css', '**/package-lock.json', '**/pnpm-lock.yaml',
                '**/yarn.lock', '**/*.Designer.cs', '**/*.egg-info/**', '**/*.dist-info/**'],
    'exclude_dirs': ['.git', '.code-graph', '.venv', 'venv', 'node_modules', 'vendor', 'bin', 'obj',
                     'dist', 'build', '__pycache__', '.next', '.nuxt', 'coverage', '.aws', '.codex', '.agents'],
    'frontend': ['frontend', 'web', 'ui', 'client', 'app', 'pages', 'components', 'src/components'],
    'cache_directory': '.code-graph',
    'cpp_encoding': 'auto',
    'cpp_header_language': 'cpp',
    'cpp_include_dirs': [],
    'max_file_bytes': 2_000_000,
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Repository:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Repository root must be a directory')

    def config(self):
        path = self.root / CONFIG_NAME
        custom = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
        if not isinstance(custom, dict) or custom.keys() - DEFAULTS.keys():
            raise ValueError('Unknown code-graph.json settings')
        result = {**DEFAULTS, **custom}
        if type(result['schema_version']) is not int or result['schema_version'] != 1:
            raise ValueError('Unsupported configuration schema')
        for name in ('include', 'exclude', 'exclude_dirs', 'frontend', 'cpp_include_dirs'):
            if not isinstance(result[name], list) or not all(isinstance(p, str) and p for p in result[name]):
                raise ValueError(f'{name} must be a list of nonempty strings')
        if not result['include']:
            raise ValueError('include must select at least one directory')
        for relative in result['include'] + result['frontend'] + result['cpp_include_dirs']:
            if Path(relative).is_absolute() or '..' in Path(relative).parts:
                raise ValueError('Scope paths must stay inside the repository')
        if type(result['max_file_bytes']) is not int or result['max_file_bytes'] < 1:
            raise ValueError('max_file_bytes must be a positive integer')
        if result['cpp_header_language'] not in ('c', 'cpp'):
            raise ValueError('cpp_header_language must be c or cpp')
        encoding = result['cpp_encoding']
        if encoding != 'auto':
            try:
                if 'abc'.encode(encoding) != b'abc' or b'abc'.decode(encoding) != 'abc':
                    raise ValueError('cpp_encoding must be ASCII-compatible')
            except (LookupError, TypeError, UnicodeError) as exc:
                raise ValueError('Invalid cpp_encoding, use auto or a Windows code page such as cp1258') from exc
        return result

    def safe_path(self, relative):
        part = Path(relative)
        if part.is_absolute() or '..' in part.parts:
            raise ValueError('Paths must be repository relative')
        path = self.root / part
        cursor = self.root
        for segment in part.parts:
            cursor = cursor / segment
            if cursor.is_symlink():
                raise ValueError(f'Symlink paths are not indexed: {relative}')
        if not path.resolve().is_relative_to(self.root):
            raise ValueError('Path escapes repository root')
        return path

    def cache_root(self):
        value = self.config()['cache_directory']
        if not isinstance(value, str) or not value:
            raise ValueError('cache_directory must be a relative path')
        path = self.safe_path(value)
        if path == self.root:
            raise ValueError('Cache directory must not be the repository root')
        return path

    def engine_digest(self):
        engine = hashlib.sha256()
        for path in sorted(Path(__file__).parent.glob('*.py')):
            engine.update(path.name.encode()); engine.update(path.read_bytes())
        engine.update(storage.compact(self.config()).encode())
        return engine.hexdigest()

    def source_paths(self):
        config = self.config()
        cache_path = self.cache_root()
        try:
            result = subprocess.run(
                ['git', '-c', 'core.fsmonitor=false', '-c', 'core.untrackedCache=false',
                 'ls-files', '--cached', '--others', '--exclude-standard', '-z'],
                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={**os.environ, 'LC_ALL': 'C'})
        except FileNotFoundError:
            result = None
        if result is not None and result.returncode == 0:
            names = sorted({os.fsdecode(p) for p in result.stdout.split(b'\0') if p})
            discovery = 'git'
        elif result is None or b'not a git repository' in result.stderr:
            names = []
            for directory, dirs, files in os.walk(self.root, followlinks=False):
                dirs[:] = sorted(d for d in dirs if d not in config['exclude_dirs'] and
                                  not (Path(directory) / d).is_symlink() and
                                  (Path(directory) / d) != cache_path)
                names.extend((Path(directory) / f).relative_to(self.root).as_posix() for f in files)
            names.sort(); discovery = 'walk'
        else:
            raise ValueError('Git source discovery failed: ' + result.stderr.decode(errors='replace')[:500])
        selected = []
        cache_relative = cache_path.relative_to(self.root).as_posix()
        for name in names:
            part = Path(name)
            if any(p in config['exclude_dirs'] for p in part.parts) or name == cache_relative or name.startswith(cache_relative + '/'):
                continue
            if name == CONFIG_NAME or not any(p == '.' or name == p.rstrip('/') or name.startswith(p.rstrip('/') + '/') for p in config['include']):
                continue
            if any(fnmatch(name, pattern) or (pattern.startswith('**/') and fnmatch(name, pattern[3:])) for pattern in config['exclude']):
                continue
            if part.suffix.lower() not in CODE_SUFFIXES | DOC_SUFFIXES:
                continue
            try:
                path = self.safe_path(name)
            except ValueError:
                continue
            if path.is_file():
                selected.append(name)
        return selected, discovery

    def fingerprints(self, paths):
        return {p: digest(self.safe_path(p).read_bytes()) for p in paths}

    def corpus(self, file):
        suffix = Path(file).suffix.lower()
        if suffix in DOC_SUFFIXES:
            return 'documentation'
        frontend = self.config()['frontend']
        if suffix in {'.jsx', '.tsx', '.razor', '.cshtml', '.vue', '.svelte'} or any(
                file == p or file.startswith(p.rstrip('/') + '/') or p.casefold() in [x.casefold() for x in Path(file).parts[:-1]]
                for p in frontend):
            return 'frontend'
        return 'backend'

    def freshness(self, graph):
        paths, _ = self.source_paths()
        current = self.fingerprints(paths)
        previous = graph.manifest['files']
        row = {'state': 'FRESH', 'added': sorted(current.keys() - previous.keys()),
               'removed': sorted(previous.keys() - current.keys()),
               'changed': sorted(k for k in current.keys() & previous.keys() if current[k] != previous[k]),
               'engine_changed': self.engine_digest() != graph.manifest['engine_sha256']}
        if row['added'] or row['removed'] or row['changed'] or row['engine_changed']:
            row['state'] = 'STALE'
        if graph.db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            row['state'] = 'DEGRADED'
        return row

    @contextmanager
    def graph(self, fresh=True):
        with cache.reader(self.cache_root()) as generation, closing(storage.Graph(generation / 'graph.sqlite')) as graph:
            if fresh:
                state = self.freshness(graph)
                if state['state'] != 'FRESH':
                    raise ValueError(f"Graph {state['state']}; run code-graph build or graph_build.")
            yield graph, generation

    def status(self):
        if not (self.cache_root() / 'current.json').exists():
            return {'state': 'MISSING', 'next': 'graph_build'}
        with self.graph(fresh=False) as (graph, generation):
            return {**self.freshness(graph), 'generation': generation.name, **graph.overview(),
                    'coverage': graph.manifest['coverage'], 'built_at': graph.manifest['built_at'],
                    'schema_version': graph.version, 'build': graph.manifest.get('build', {})}

    def extraction_digest(self):
        """Separate parser identity from retrieval/CLI edits for safe fragment reuse."""
        engine = hashlib.sha256()
        for name in ('extract.py', 'metadata.py', 'native.py', 'languages.py', 'links.py', 'imports.py'):
            engine.update(Path(__file__).with_name(name).read_bytes())
        engine.update(f'python-{sys.version_info.major}.{sys.version_info.minor}'.encode())
        config = self.config()
        engine.update(storage.compact([config['cpp_encoding'], config['cpp_header_language']]).encode())
        for package in (*languages.VERSIONS, 'tree-sitter', 'tree-sitter-c', 'tree-sitter-cpp', 'tree-sitter-c-sharp', 'tree-sitter-javascript', 'tree-sitter-typescript'):
            try:
                version = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                version = 'unavailable'
            engine.update(f'{package}={version}'.encode())
        return engine.hexdigest()

    def build(self, full=False):
        if type(full) is not bool:
            raise ValueError('full must be boolean')
        result = self._build(full)
        root = self.cache_root()
        if cache.policy(root)['auto_prune'] and not result.get('unchanged'):
            try:
                retention = cache.prune(root, apply=True)
                result['retention'] = {'deleted': retention['deleted'], 'freed_bytes': retention['freed_bytes']}
            except (ValueError, OSError, sqlite3.Error) as exc:
                result['retention'] = {'deferred': str(exc)}
        return result

    def _build(self, full):
        root = self.cache_root()
        with cache.staging(root) as generation, ExitStack() as readers:
            paths, discovery = self.source_paths()
            stamp = self.engine_digest()
            parse_stamp = self.extraction_digest()
            fingerprints = self.fingerprints(paths)
            previous = None
            if not full and (root / 'current.json').exists():
                try:
                    previous, previous_generation = readers.enter_context(self.graph(fresh=False))
                    if previous.db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                        previous = None
                except (ValueError, OSError, sqlite3.Error):
                    previous = None
            if previous is not None and previous.version == storage.SCHEMA and fingerprints == previous.manifest['files'] and stamp == previous.manifest['engine_sha256'] and parse_stamp == previous.manifest.get('extraction_sha256'):
                return {'state': 'FRESH', 'generation': previous_generation.name, 'unchanged': True,
                        'files': len(paths) - len(previous.manifest['coverage']['skipped']),
                        'nodes': previous.overview()['nodes'], 'edges': previous.overview()['edges'],
                        'bytes': (previous_generation / 'graph.sqlite').stat().st_size,
                        'parsed_files': 0, 'reused_files': previous.db.execute('SELECT count(*) FROM extraction_cache').fetchone()[0],
                        'removed_files': 0, 'coverage': previous.manifest['coverage']}
            configuration = self.config()
            extractor = Extractor(configuration['cpp_encoding'], configuration['cpp_include_dirs'],
                                  configuration['cpp_header_language'])
            extractions = {}
            skipped, file_level, sources = [], [], []
            parsed_count = reused_count = 0
            parsed = native.SUFFIXES | languages.GRAMMARS.keys() | languages.EMBEDDED | {'.py', '.cs', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.sql'}
            for file in paths:
                data = self.safe_path(file).read_bytes()
                if digest(data) != fingerprints[file]:
                    raise ValueError(f'Source changed during extraction: {file}; retry build')
                if len(data) > configuration['max_file_bytes']:
                    skipped.append({'file': file, 'reason': 'max_file_bytes'})
                    continue
                corpus = self.corpus(file)
                fragment = previous.extraction(file, fingerprints[file], parse_stamp) if previous is not None else None
                if fragment is not None and fragment['corpus'] == corpus:
                    extractor.nodes.extend(fragment['nodes'])
                    extractor.edges.extend(fragment['edges'])
                    extractor.pending.extend(fragment['pending'])
                    extractor.facts.extend(fragment['facts'])
                    reused_count += 1
                else:
                    fact_start = len(extractor.facts)
                    node_start, edge_start, pending_start = len(extractor.nodes), len(extractor.edges), len(extractor.pending)
                    if corpus == 'documentation':
                        metadata.document(extractor, file, data.decode('utf-8-sig', errors='replace'))
                    else:
                        try:
                            extractor.file(file, corpus, data)
                        except UnicodeDecodeError as exc:
                            raise ValueError(f'Cannot decode {file} with {exc.encoding}. Check cpp_encoding.') from exc
                    fragment = {'corpus': corpus, 'facts': extractor.facts[fact_start:], 'nodes': extractor.nodes[node_start:],
                                'edges': extractor.edges[edge_start:], 'pending': extractor.pending[pending_start:]}
                    parsed_count += 1
                extractions[file] = {'sha256': fingerprints[file], 'engine': parse_stamp, 'fragment': fragment}
                if corpus != 'documentation' and Path(file).suffix.lower() not in parsed:
                    file_level.append(file)
                if file.endswith('.cs'):
                    sources.append((file, data.decode('utf-8-sig', errors='replace')))
            if extractor.diagnostics:
                raise ValueError('Extraction failed; previous generation preserved. ' + storage.compact(extractor.diagnostics[:20]))
            nodes, edges = extractor.finish()
            metadata.enrich_models(nodes, edges, sources)
            removed = len(previous.manifest['files'].keys() - fingerprints.keys()) if previous else 0
            manifest = {'files': fingerprints, 'engine_sha256': stamp, 'extraction_sha256': parse_stamp,
                        'built_at': datetime.now(timezone.utc).isoformat(),
                        'build': {'parsed_files': parsed_count, 'reused_files': reused_count, 'removed_files': removed},
                        'coverage': {'discovery': discovery, 'skipped': skipped, 'file_level': file_level,
                                     'resolution': 'syntax candidates; not compiler or runtime proof'}}
            storage.create(generation / 'graph.sqlite', nodes, edges, manifest, extractions)
            after, _ = self.source_paths()
            if paths != after or fingerprints != self.fingerprints(after) or stamp != self.engine_digest() or parse_stamp != self.extraction_digest():
                raise ValueError('Sources/configuration changed during build; previous generation preserved. Retry build.')
            cache.publish(root, generation)
            return {'state': 'FRESH', 'generation': generation.name, 'unchanged': False,
                    'files': len(paths) - len(skipped), 'nodes': len(nodes), 'edges': len(edges),
                    'bytes': (generation / 'graph.sqlite').stat().st_size,
                    'parsed_files': parsed_count, 'reused_files': reused_count, 'removed_files': removed,
                    'coverage': manifest['coverage']}

    def watch(self, interval=1.0, debounce=0.5, max_cycles=None):
        """Poll source content, debounce edits, and publish only coherent generations."""
        import math
        if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not math.isfinite(interval) or interval < 0.05:
            raise ValueError('interval must be a finite number >= 0.05 seconds')
        if isinstance(debounce, bool) or not isinstance(debounce, (int, float)) or not math.isfinite(debounce) or debounce < 0:
            raise ValueError('debounce must be a finite nonnegative number')
        if max_cycles is not None and (type(max_cycles) is not int or max_cycles < 1):
            raise ValueError('max_cycles must be a positive integer')
        previous = pending = None
        stable_since = time.monotonic()
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            try:
                paths, _ = self.source_paths()
                snapshot = (self.engine_digest(), self.extraction_digest(), self.fingerprints(paths))
            except (ValueError, OSError, sqlite3.Error) as exc:
                yield {'event': 'scan_error', 'error': str(exc), 'previous_generation_preserved': True}
                cycles += 1
                if max_cycles is None or cycles < max_cycles:
                    time.sleep(interval)
                continue
            if snapshot != pending:
                pending, stable_since = snapshot, time.monotonic()
            if snapshot != previous and (previous is None or time.monotonic() - stable_since >= debounce):
                try:
                    result = self.build()
                    yield {'event': 'unchanged' if result.get('unchanged') else 'built', **result}
                    previous = snapshot
                except (ValueError, OSError, sqlite3.Error) as exc:
                    yield {'event': 'build_error', 'error': str(exc), 'previous_generation_preserved': True}
                    # Invalid syntax waits for edits; transient locks and concurrent saves retry.
                    if str(exc).startswith('Extraction failed;'):
                        previous = snapshot
            cycles += 1
            if max_cycles is None or cycles < max_cycles:
                time.sleep(interval)

    def source(self, graph, file, start, end):
        expected = graph.manifest['files'].get(file)
        if expected is None:
            raise ValueError('Source is not in the graph; rebuild or check scope')
        data = self.safe_path(file).read_bytes()
        if digest(data) != expected:
            raise ValueError(f'Source changed: {file}; rebuild graph')
        if native.supports(file):
            text, _ = native.decode(data, self.config()['cpp_encoding'])
            lines = text.replace('\r\n', '\n').removesuffix('\n').split('\n')
        else:
            lines = data.decode('utf-8-sig', errors='replace').splitlines()
        if start > max(1, len(lines)):
            raise ValueError('Requested line is beyond the end of the source file')
        end = min(end, len(lines))
        return {'file': file, 'line': start, 'end_line': end, 'text': '\n'.join(lines[start - 1:end])}
