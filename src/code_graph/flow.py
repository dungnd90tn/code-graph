"""Bounded breadth-first call evidence. Never traverse unresolved placeholders."""
from collections import deque

from .languages import TYPES

DIRECT = ('calls', 'constructs', 'renders')
RELATIONS = DIRECT + ('dispatches', 'reflects', 'http', 'publishes', 'handles')
MEMBERS = {'function', 'function_item', 'method', 'method_definition', 'function_definition',
           'function_declaration', 'method_declaration', 'constructor', 'constructor_declaration',
           'method_signature', 'function_signature', 'local_function_statement', 'init_declaration', 'property_declaration'}


def resolve(graph, query):
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        raise ValueError('Use a nonempty symbol or node ID up to 2000 characters')
    rows = graph.db.execute('''SELECT id FROM nodes WHERE id=? OR
        (kind!='external' AND (qualified=? OR label=?)) ORDER BY id LIMIT 201''',
        (query, query, query)).fetchall()
    nodes = [graph.node(row[0]) for row in rows]
    if len(nodes) == 1:
        return nodes[0]
    types = [node for node in nodes if node['kind'] in TYPES]
    if len(types) == 1 and all(n == types[0] or n['kind'] == 'constructor_declaration' or
                               n.get('qualified') == query + '::' + query for n in nodes):
        return types[0]
    # A single C/C++ body and its matching prototypes represent one entry.
    bodies = [n for n in nodes if n.get('metadata', {}).get('definition')]
    if len(nodes) <= 200 and len(bodies) == 1 and all(
            n.get('qualified') == bodies[0]['qualified'] and
            n.get('metadata', {}).get('parameters') == bodies[0]['metadata']['parameters']
            for n in nodes):
        return bodies[0]
    raise ValueError(f'{"Ambiguous" if nodes else "Missing"} symbol {query!r}. Use graph_search and an exact node ID.')


def trace(graph, root, direction, depth, limit, include_hints=True):
    nodes = [root]
    edges = []
    distances = {root['id']: 0}
    queue = deque([root])
    truncated = False
    while queue:
        current = queue.popleft()
        current_id = current['id']
        level = distances[current_id]
        if level >= depth:
            continue
        # A type exposes its methods. Never follow containment up into a file.
        if level == 0 and current['kind'] in TYPES:
            members = graph.edges([current_id], 'outgoing', ['contains'], limit=500)
            truncated |= len(members) > 500
            for edge in members[:500]:
                target = graph.node(edge['target'])
                if target['kind'] in MEMBERS and target['id'] not in distances:
                    if len(nodes) >= limit:
                        return nodes, edges, distances, True
                    distances[target['id']] = level + 1
                    nodes.append(target)
                    edges.append(edge)
                    queue.append(target)
        calls = graph.edges([current_id], direction, RELATIONS if include_hints else DIRECT, limit=500)
        truncated |= len(calls) > 500
        for edge in calls[:500]:
            other = edge['source' if direction == 'incoming' else 'target']
            if len(edges) >= limit * 3:
                return nodes, edges, distances, True
            if other not in distances:
                if len(nodes) >= limit:
                    return nodes, edges, distances, True
                node = graph.node(other)
                distances[other] = level + 1
                nodes.append(node)
                if node['kind'] != 'external':
                    queue.append(node)
            if len(edge.get('candidates', [])) > 8:
                edge['candidates_found'] = len(edge['candidates'])
                edge['candidates'] = edge['candidates'][:8]
                truncated = True
            edges.append(edge)
    return nodes, edges, distances, truncated


def compact_trace(result, max_bytes):
    """Keep a connected BFS prefix. Edge endpoints index the returned node rows."""
    from .storage import compact

    def encode(count, tree_only=False):
        nodes = result['nodes'][:count]
        position = {n['id']: i for i, n in enumerate(nodes)}
        files = {}

        def file_ref(item):
            if item.get('file'):
                return files.setdefault(item['file'], len(files))
            return None

        rows = [[n['qualified'] if n.get('qualified') else n['label'], n['kind'], file_ref(n),
                 n.get('line'), n['distance'], n['id']] for n in nodes]
        edges = []
        candidates = {}
        seen = {nodes[0]['id']}
        for edge in result['edges']:
            if edge['source'] not in position or edge['target'] not in position:
                continue
            if tree_only and edge['source'] in seen and edge['target'] in seen:
                continue
            seen.update((edge['source'], edge['target']))
            if edge.get('candidates'):
                candidates[str(len(edges))] = edge['candidates']
            edges.append([position[edge['source']], position[edge['target']], edge['relation'],
                          file_ref(edge), edge.get('line'), edge.get('column_number'), edge['resolution']])
        data = {k: result[k] for k in ('generation', 'freshness', 'direction', 'depth', 'include_hints',
                                       'traversal_truncated')}
        data.update(format='compact', files=list(files),
                    node_columns=['name', 'kind', 'file_index', 'line', 'distance', 'id'],
                    edge_columns=['source_index', 'target_index', 'relation', 'file_index', 'line', 'column', 'resolution'],
                    nodes=rows, edges=edges, truncated=result['truncated'] or count < len(result['nodes']) or len(edges) < len(result['edges']))
        if candidates:
            data['candidates_by_edge_index'] = candidates
        data['budget'] = {'max_bytes': max_bytes, 'bytes': 0, 'estimated_tokens': 0, 'token_estimator': 'utf8_bytes/4'}
        while True:
            size = len(compact(data).encode())
            if data['budget']['bytes'] == size:
                return data
            data['budget'].update(bytes=size, estimated_tokens=(size + 3) // 4)

    full = encode(len(result['nodes']))
    if full['budget']['bytes'] <= max_bytes:
        return full
    low, high = 1, len(result['nodes'])
    best = None
    while low <= high:
        count = (low + high) // 2
        data = encode(count)
        if data['budget']['bytes'] > max_bytes:
            data = encode(count, tree_only=True)
        if data['budget']['bytes'] <= max_bytes:
            best = data
            low = count + 1
        else:
            high = count - 1
    if best is None:
        raise ValueError('Entry evidence exceeds this budget. Increase max_bytes.')
    return best
