"""Repository discovery and generation publication, independent of agent clients."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from fnmatch import fnmatch
import hashlib
import json
import os
from pathlib import Path
import subprocess

from . import cache, metadata, storage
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
        for name in ('include', 'exclude', 'exclude_dirs', 'frontend'):
            if not isinstance(result[name], list) or not all(isinstance(p, str) and p for p in result[name]):
                raise ValueError(f'{name} must be a list of nonempty strings')
        if not result['include']:
            raise ValueError('include must select at least one directory')
        for relative in result['include'] + result['frontend']:
            if Path(relative).is_absolute() or '..' in Path(relative).parts:
                raise ValueError('Scope paths must stay inside the repository')
        if type(result['max_file_bytes']) is not int or result['max_file_bytes'] < 1:
            raise ValueError('max_file_bytes must be a positive integer')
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
                    'coverage': graph.manifest['coverage'], 'built_at': graph.manifest['built_at']}

    def build(self):
        root = self.cache_root()
        with cache.staging(root) as generation:
            paths, discovery = self.source_paths()
            stamp = self.engine_digest()
            fingerprints = self.fingerprints(paths)
            extractor = Extractor()
            skipped, file_level, sources = [], [], []
            parsed = {'.py', '.cs', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.sql'}
            for file in paths:
                data = self.safe_path(file).read_bytes()
                if digest(data) != fingerprints[file]:
                    raise ValueError(f'Source changed during extraction: {file}; retry build')
                if len(data) > self.config()['max_file_bytes']:
                    skipped.append({'file': file, 'reason': 'max_file_bytes'}); continue
                corpus = self.corpus(file)
                if corpus == 'documentation':
                    metadata.document(extractor, file, data.decode('utf-8-sig', errors='replace'))
                else:
                    extractor.file(file, corpus, data)
                    if Path(file).suffix.lower() not in parsed:
                        file_level.append(file)
                    if file.endswith('.cs'):
                        sources.append((file, data.decode('utf-8-sig', errors='replace')))
            if extractor.diagnostics:
                raise ValueError('Extraction failed; previous generation preserved. ' + storage.compact(extractor.diagnostics[:20]))
            nodes, edges = extractor.finish()
            metadata.enrich_models(nodes, edges, sources)
            manifest = {'files': fingerprints, 'engine_sha256': stamp,
                        'built_at': datetime.now(timezone.utc).isoformat(),
                        'coverage': {'discovery': discovery, 'skipped': skipped, 'file_level': file_level,
                                     'resolution': 'syntax candidates; not compiler or runtime proof'}}
            storage.create(generation / 'graph.sqlite', nodes, edges, manifest)
            after, _ = self.source_paths()
            if paths != after or fingerprints != self.fingerprints(after) or stamp != self.engine_digest():
                raise ValueError('Sources/configuration changed during build; previous generation preserved. Retry build.')
            cache.publish(root, generation)
            return {'state': 'FRESH', 'generation': generation.name, 'files': len(paths) - len(skipped),
                    'nodes': len(nodes), 'edges': len(edges), 'bytes': (generation / 'graph.sqlite').stat().st_size,
                    'coverage': manifest['coverage']}

    def source(self, graph, file, start, end):
        expected = graph.manifest['files'].get(file)
        if expected is None:
            raise ValueError('Source is not in the graph; rebuild or check scope')
        data = self.safe_path(file).read_bytes()
        if digest(data) != expected:
            raise ValueError(f'Source changed: {file}; rebuild graph')
        lines = data.decode('utf-8-sig', errors='replace').splitlines()
        if start > max(1, len(lines)):
            raise ValueError('Requested line is beyond the end of the source file')
        end = min(end, len(lines))
        return {'file': file, 'line': start, 'end_line': end, 'text': '\n'.join(lines[start - 1:end])}
