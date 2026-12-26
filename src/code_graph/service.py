"""Progressive retrieval and exact UTF-8 response budgets shared by CLI and MCP."""
import math
from . import flow
from .project import CORPORA, Repository
from .storage import compact


def byte_size(value):
    return len(compact(value).encode('utf-8'))


def bounded(result, max_bytes):
    """Fit the entire JSON payload, preserving valid node/edge references."""
    result['budget'] = {'max_bytes': max_bytes, 'bytes': 0, 'estimated_tokens': 0, 'token_estimator': 'utf8_bytes/4'}
    result.setdefault('truncated', False)
    while True:
        ids = {n['id'] for n in result.get('nodes', [])}
        if 'edges' in result:
            result['edges'] = [e for e in result['edges'] if e['source'] in ids and e['target'] in ids]
        if 'seeds' in result:
            result['seeds'] = [n for n in result['seeds'] if n in ids]
        # Length can change when the length itself gains a digit.
        for _ in range(5):
            size = byte_size(result)
            result['budget']['bytes'] = size
            result['budget']['estimated_tokens'] = math.ceil(size / 4)
        if byte_size(result) <= max_bytes:
            return result
        result['truncated'] = True
        snippets = result.get('snippets', [])
        if result.get('edges') and byte_size(result['edges']) > max_bytes * .2:
            result['edges'].pop()
        elif len(result.get('nodes', [])) > 1 and byte_size(result['nodes']) > max_bytes * .45:
            result['nodes'].pop()
            files = {n.get('file') for n in result['nodes']}
            if snippets:
                result['snippets'] = [s for s in snippets if s['file'] in files]
        elif snippets:
            last = snippets[-1]
            lines = last['text'].splitlines()
            if len(lines) > 3:
                last['text'] = '\n'.join(lines[:max(1, len(lines) // 2)])
                last['end_line'] = last['line'] + len(last['text'].splitlines()) - 1
                last['truncated'] = True
            else:
                snippets.pop()
        elif result.get('edges'):
            result['edges'].pop()
        elif result.get('nodes'):
            result['nodes'].pop()
        else:
            raise ValueError('Response metadata exceeds budget; increase max_bytes')


def validate(corpus='all', limit=30, max_bytes=16000, depth=1, direction='both', **_):
    if corpus not in CORPORA:
        raise ValueError('Unknown corpus')
    for name, value, low, high in [('limit', limit, 1, 200), ('depth', depth, 0, 3), ('max_bytes', max_bytes, 1024, 1_000_000)]:
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'{name} must be an integer between {low} and {high}')
    if direction not in {'both', 'outgoing', 'incoming'}:
        raise ValueError('direction must be both, outgoing, or incoming')


def compact_node(node, distance=0):
    keys = ('id', 'label', 'kind', 'file', 'line', 'end_line', 'qualified', 'signature', 'summary', 'metadata')
    return {**{k: node[k] for k in keys if node.get(k) not in (None, '')}, 'distance': distance}


def coverage_summary(coverage):
    return {**{k: v for k, v in coverage.items() if k not in {'skipped', 'file_level'}},
            'skipped_count': len(coverage['skipped']), 'skipped_sample': coverage['skipped'][:8],
            'file_level_count': len(coverage['file_level']), 'file_level_sample': coverage['file_level'][:8]}


class Service:
    def __init__(self, root):
        self.repository = Repository(root)

    def status(self):
        result = self.repository.status()
        if 'coverage' in result:
            result['coverage'] = coverage_summary(result['coverage'])
        for key in ('added', 'removed', 'changed'):
            if key in result:
                result[key + '_count'] = len(result[key]); result[key] = result[key][:20]
        return result

    def build(self, full=False):
        result = self.repository.build(full=full)
        result['coverage'] = coverage_summary(result['coverage'])
        return result

    def map(self, max_bytes=16000, **options):
        validate(max_bytes=max_bytes)
        with self.repository.graph() as (graph, generation):
            overview = graph.overview()
            result = {'generation': generation.name, 'freshness': 'FRESH',
                      'node_count': overview.pop('nodes'), 'edge_count': overview.pop('edges'), **overview,
                      'coverage': coverage_summary(graph.manifest['coverage'])}
            rows = graph.db.execute('''SELECT f.path,count(n.id) AS symbols FROM files f
                        JOIN nodes n ON n.file_id=f.id GROUP BY f.id ORDER BY symbols DESC,f.path LIMIT 30''')
            # A map is a ranked file inventory, not source code or a full graph export.
            result['nodes'] = [{'id': r['path'], 'file': r['path'], 'symbols': r['symbols']} for r in rows]
            result['truncated'] = sum(c['files'] for c in result['corpora']) > len(result['nodes'])
            return bounded(result, max_bytes)

    def context(self, query, corpus='all', path_prefix='', kind=None, limit=30, depth=1,
                direction='both', max_bytes=16000, budget_tokens=None, include_source=True, relations=None):
        if budget_tokens is not None:
            if type(budget_tokens) is not int or not 256 <= budget_tokens <= 250000:
                raise ValueError('budget_tokens must be an integer between 256 and 250000')
            max_bytes = min(max_bytes, budget_tokens * 4)
        validate(corpus=corpus, limit=limit, depth=depth, max_bytes=max_bytes, direction=direction)
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            raise ValueError('query must contain 1..2000 characters')
        if not isinstance(path_prefix, str) or (kind is not None and not isinstance(kind, str)):
            raise ValueError('path_prefix and kind must be strings')
        if type(include_source) is not bool:
            raise ValueError('include_source must be boolean')
        if relations is not None and (not isinstance(relations, list) or not all(isinstance(r, str) for r in relations)):
            raise ValueError('relations must be an array of relation names')
        with self.repository.graph() as (graph, generation):
            candidates = graph.search(query, corpus, path_prefix, kind, limit=limit + 1)
            exact = [n for n in candidates if query.casefold() in {
                n.casefold(), graph.node(n)['label'].casefold(), graph.node(n).get('qualified', '').casefold()}]
            seeds = (exact or candidates[:min(8, limit)]) if depth else candidates[:limit]
            ranked, distances, cut = graph.walk(seeds, depth, direction, relations)
            # External references are useful evidence but should not displace local declarations.
            node_cache = {node_id: graph.node(node_id) for node_id in ranked}
            order = {n: i for i, n in enumerate(ranked)}
            ranked.sort(key=lambda n: (distances[n] != 0, node_cache[n]['kind'] == 'external', order[n]))
            selected = []
            for node_id in ranked:
                node = node_cache[node_id]
                # Corpus and path filters also constrain returned neighbors.
                if corpus != 'all' and node.get('corpus') not in {corpus, None}:
                    continue
                if path_prefix and node.get('file') and not (node['file'] == path_prefix.rstrip('/') or node['file'].startswith(path_prefix.rstrip('/') + '/')):
                    continue
                selected.append(compact_node(node, distances[node_id]))
                if len(selected) == limit:
                    break
            ids = {n['id'] for n in selected}
            all_edges = graph.edges(ids, relations=relations, limit=6000)
            edges = [e for e in all_edges if e['source'] in ids and e['target'] in ids]
            edges.sort(key=lambda e: (e['relation'] == 'contains', e.get('file', ''), e.get('line', 0)))
            # Candidate lists stay bounded; the external node records candidate_count.
            for edge in edges:
                if len(edge.get('candidates', [])) > 8:
                    edge['candidates_found'] = len(edge['candidates']); edge['candidates'] = edge['candidates'][:8]
            result = {'generation': generation.name, 'freshness': 'FRESH', 'query': query, 'corpus': corpus,
                      'seeds': seeds, 'matches_at_least': len(candidates), 'visited_nodes': len(ranked),
                      'traversal_truncated': cut, 'truncated': cut or len(candidates) > len(seeds) or len(ranked) > len(selected) or len(edges) > limit * 2 or len(all_edges) > 6000,
                      'nodes': selected, 'edges': edges[:limit * 2], 'snippets': [],
                      'next': 'Narrow query/path or use graph_read for exact source. Truncation never proves absence.'}
            if include_source:
                intervals = {}
                # Avoid spending all the context on file containers and external symbols.
                for node in selected:
                    if 'file' not in node or node['kind'] in {'external', 'file', 'document'}:
                        continue
                    if node['distance'] and node.get('end_line', 1) - node.get('line', 1) > 80:
                        continue
                    start = max(1, node.get('line', 1) - 1)
                    end = min(node.get('end_line', start) + 1, start + 39)
                    spans = intervals.setdefault(node['file'], [])
                    remaining = [(start, end)]
                    for a, b in spans:
                        following = []
                        for x, y in remaining:
                            if y < a or x > b:
                                following.append((x, y))
                            else:
                                if x < a:
                                    following.append((x, a - 1))
                                if y > b:
                                    following.append((b + 1, y))
                        remaining = following
                    spans.extend(remaining)
                for file, spans in intervals.items():
                    # Preserve relevance order: an earlier file position need not be a better match.
                    merged = []
                    for a, b in spans:
                        if not any(a >= x and b <= y for x, y in merged):
                            merged.append((a, b))
                    for a, b in merged:
                        result['snippets'].append(self.repository.source(graph, file, a, b))
            return bounded(result, max_bytes)

    def search(self, query, **options):
        options.pop('depth', None); options.pop('include_source', None)
        return self.context(query, depth=0, include_source=False, **options)

    def read(self, file, line=1, end_line=None, max_bytes=16000):
        validate(max_bytes=max_bytes)
        if not isinstance(file, str):
            raise ValueError('file must be a relative path')
        if type(line) is not int or line < 1 or (end_line is not None and (type(end_line) is not int or end_line < line)):
            raise ValueError('Source lines must be positive integers in ascending order')
        requested_end = end_line if end_line is not None else line + 79
        end_line = min(requested_end, line + 499)
        with self.repository.graph() as (graph, generation):
            snippet = self.repository.source(graph, file, line, end_line)
            return bounded({'generation': generation.name, 'freshness': 'FRESH', 'snippets': [snippet],
                            'truncated': requested_end > end_line and snippet['end_line'] == end_line}, max_bytes)

    def flow(self, query, direction='outgoing', depth=3, limit=30, max_bytes=12000, include_hints=True, compact=False):
        validate(direction=direction, limit=limit, max_bytes=max_bytes)
        if type(compact) is not bool:
            raise ValueError('compact must be boolean')
        if type(include_hints) is not bool:
            raise ValueError('include_hints must be boolean')
        if direction == 'both' or type(depth) is not int or not 1 <= depth <= 12:
            raise ValueError('Use incoming or outgoing and depth 1..12')
        with self.repository.graph() as (graph, generation):
            root = flow.resolve(graph, query)
            nodes, edges, distances, cut = flow.trace(graph, root, direction, depth, limit, include_hints)
            result = {'generation': generation.name, 'freshness': 'FRESH', 'direction': direction,
                      'depth': depth, 'include_hints': include_hints, 'seeds': [root['id']], 'traversal_truncated': cut,
                      'truncated': cut, 'edges': edges,
                      'nodes': [{k: n[k] for k in ('id', 'qualified', 'label', 'kind', 'file', 'line') if k in n}
                                | {'distance': distances[n['id']]} for n in nodes]}
            if compact:
                return flow.compact_trace(result, max_bytes)
            # Trim from the BFS tail, keeping every displayed node connected to the entry.
            while byte_size(result) + 110 > max_bytes and len(result['nodes']) > 1:
                removed = result['nodes'].pop()['id']
                result['edges'] = [e for e in result['edges'] if removed not in (e['source'], e['target'])]
                result['truncated'] = True
            return bounded(result, max_bytes)

    def path(self, source, target, directed=False, max_bytes=16000, relations=None):
        validate(max_bytes=max_bytes)
        if not isinstance(source, str) or not isinstance(target, str) or type(directed) is not bool:
            raise ValueError('source/target must be strings and directed must be boolean')
        if relations is not None and (not isinstance(relations, list) or not relations or
                                      len(relations) > 30 or not all(isinstance(r, str) and r for r in relations)):
            raise ValueError('relations must contain 1..30 nonempty relation names')
        with self.repository.graph() as (graph, generation):
            def endpoint(text):
                try:
                    return flow.resolve(graph, text)['id']
                except ValueError:
                    # Preserve the existing unique lexical fallback for path endpoints.
                    ids = graph.search(text, limit=2) if text.strip() and len(text) <= 2000 else []
                    if len(ids) != 1:
                        raise
                    return ids[0]

            start, end = endpoint(source), endpoint(target)
            route, edges, cut = graph.route(start, end, directed, relations=relations)
            return bounded({'generation': generation.name, 'freshness': 'FRESH', 'hops': len(route) - 1 if route else None,
                            'traversal_truncated': cut, 'truncated': cut,
                            'nodes': [compact_node(graph.node(n), i) for i, n in enumerate(route)],
                            'edges': edges, 'meaning': 'Static path. Check each edge resolution against source.'}, max_bytes)
