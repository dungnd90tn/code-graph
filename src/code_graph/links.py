"""Collect static integration evidence and join it across the current snapshot."""
import ast
from collections import defaultdict
import re

from .languages import family, TYPES
from .flow import MEMBERS

VERBS = {'get', 'put', 'post', 'delete', 'patch', 'head', 'options'}
PATH = re.compile(r'/[\w./~-]*')
SYMBOL = re.compile(r'[\w$]+(?:\.[\w$]+)*')
TOPIC = re.compile(r'[\w.:-]{1,160}')


def literal(value):
    match = re.fullmatch(r"""(['"])([^'"\\\n]*)\1""", value)
    return match[2] if match else ''


def python_call(ex, node, callee, owner, file, decorator=False):
    args = node.args
    if not args:
        return False
    first = args[0].value if isinstance(args[0], ast.Constant) else None
    receiver, _, method = callee.rpartition('.')
    if not isinstance(first, str):
        return False
    kind = ''
    if method in VERBS and PATH.fullmatch(first):
        if decorator and receiver in {'app', 'router', 'api'}:
            kind = 'route'
        elif receiver in {'requests', 'httpx', 'client', 'session'}:
            kind = 'request'
        key = method.upper() + ' ' + first
    elif TOPIC.fullmatch(first) and method in {'publish', 'emit', 'subscribe', 'on'}:
        key = first
        if method in {'publish', 'emit'}:
            kind = 'publish'
        elif decorator:
            kind = 'consumer'
        elif len(args) > 1 and isinstance(args[1], ast.Name):
            ex.fact('consumer', key, args[1].id, file, node.lineno, node.col_offset)
            return True
    if kind:
        ex.fact(kind, key, owner, file, node.lineno, node.col_offset)
        return True
    return False


def syntax_call(ex, item, raw, callee, owner, file, line, callbacks):
    args = item.child_by_field_name('arguments')
    arguments = [n for n in args.named_children if n.type != 'comment'] if args else []
    values = [callbacks.get(n.id) or raw(n).strip() for n in arguments]
    first = literal(values[0]) if values else ''
    location = file, line, item.start_point.column
    receiver, _, method = callee.rpartition('.')
    if family(file) == 'dotnet':
        registration = re.search(r'\bAdd(?:Scoped|Transient|Singleton)\s*<\s*([\w.]+)\s*,\s*([\w.]+)\s*>$', callee)
        if registration:
            ex.fact('binding', registration[1], registration[2], *location)
            return True
        if method == 'Invoke':
            reflection = re.fullmatch(r'typeof\(([\w.]+)\)\.GetMethod\("(\w+)"\)\??\.Invoke', callee)
            if reflection:
                ex.reference(owner, '.'.join(reflection.groups()), 'reflects', *location)
                return True
        if method == 'Publish' and values:
            event = re.match(r'new\s+([\w.]+)\s*[(\{]', values[0])
            if event:
                ex.fact('publish', 'type:' + event[1], owner, *location)
                return True
    lower = method.lower()
    if PATH.fullmatch(first):
        handler = values[1] if len(values) == 2 else ''
        if receiver in {'app', 'router', 'api', 'endpoints'} and SYMBOL.fullmatch(handler):
            verb = lower.removeprefix('map')
            if verb in VERBS:
                ex.fact('route', verb.upper() + ' ' + first, handler, *location)
                return True
        verb = lower.removesuffix('async')
        if callee == 'fetch':
            if len(values) == 1:
                verb = 'get'
            elif len(values) == 2 and args.named_children[-1].type == 'object':
                props = args.named_children[-1].named_children
                methods = [p for p in props if p.type == 'pair' and raw(p.child_by_field_name('key')).strip('"\'') == 'method']
                if len(methods) != 1 or any(p.type != 'pair' for p in props):
                    return False
                verb = literal(raw(methods[0].child_by_field_name('value'))).lower()
            else:
                return False
        elif receiver.lower().lstrip('_') not in {'axios', 'client', 'http', 'httpclient'}:
            return False
        if verb in VERBS:
            ex.fact('request', verb.upper() + ' ' + first, owner, *location)
            return True
    if TOPIC.fullmatch(first) and receiver:
        if lower in {'publish', 'emit'}:
            ex.fact('publish', first, owner, *location)
            return True
        if lower in {'subscribe', 'on'} and len(values) == 2 and SYMBOL.fullmatch(values[1]):
            ex.fact('consumer', first, values[1], *location)
            return True
    return False


def dotnet_handler(ex, item, raw, owner, file, offset):
    container = item.parent.parent
    if not container or container.type != 'class_declaration':
        return
    if raw(item.child_by_field_name('name')) == 'Consume':
        params = raw(item.child_by_field_name('parameters'))
        event = re.search(r'\bConsumeContext\s*<\s*([\w.]+)\s*>', params)
        if event:
            ex.fact('consumer', 'type:' + event[1], owner, file, item.start_point.row + 1 + offset, 0)

    def attributes(node):
        for group in node.named_children:
            if group.type == 'attribute_list':
                for attr in group.named_children:
                    if attr.type == 'attribute':
                        yield attr

    prefixes = [raw(attr) for attr in attributes(container) if raw(attr.child_by_field_name('name')) == 'Route']
    prefix = ''
    if prefixes:
        match = re.fullmatch(r'Route\(\s*"([\w/.-]+)"\s*\)', prefixes[0])
        if not match or len(prefixes) != 1:
            return
        prefix = match[1].strip('/')
    for attr in attributes(item):
        match = re.fullmatch(r'Http(\w+)(?:\(\s*"([\w/.-]*)"\s*\))?', raw(attr))
        if match and match[1].lower() in VERBS:
            suffix = match[2] or ''
            path = suffix if suffix.startswith('/') else '/' + '/'.join(filter(None, [prefix, suffix]))
            ex.fact('route', match[1].upper() + ' ' + path, owner, file, attr.start_point.row + 1 + offset,
                    attr.start_point.column)


def connect(ex, by_id, declarations, modules):
    """Recompute links after fragment reuse. Never persist resolved links in a fragment."""
    from .extract import identifier

    def lookup(file, name, kinds):
        imported = modules.resolve(file, name)
        if imported is not None:
            return [n for n in imported if n['kind'] in kinds]
        group = declarations.get((family(file), name.split('.')[-1]), [])
        return [n for n in group if n['kind'] in kinds and
                ('.' not in name or n['qualified'] == name or n['qualified'].endswith('.' + name))]

    def link(source, targets, relation, key, file, line, col, hint):
        ids = sorted(set(targets))
        if len(ids) == 1:
            ex.edge(source, ids[0], relation, file, line, column=col, resolution=hint)
            return
        unknown = identifier('unknown-link', relation, file, key, *ids)
        if unknown not in by_id:
            node = {'id': unknown, 'label': key, 'kind': 'external', 'metadata': {'candidate_count': len(ids)}}
            ex.nodes.append(node)
            by_id[unknown] = node
        ex.edge(source, unknown, relation, file, line, column=col, candidates=ids,
                resolution='ambiguous' if ids else 'external_or_unresolved')

    file_ids = {n['file']: n['id'] for n in ex.nodes if n['kind'] == 'file'}
    registrations = defaultdict(list)
    bindings = defaultdict(list)
    members = defaultdict(lambda: defaultdict(list))
    bases = defaultdict(list)
    for edge in ex.edges:
        child = by_id[edge['target']]
        if edge['relation'] == 'contains' and child['kind'] in MEMBERS and by_id[edge['source']]['kind'] in TYPES:
            members[edge['source']][child['label']].append(child['id'])
        if edge['relation'] == 'inherits' and child['kind'] in TYPES:
            bases[child['id']].append(edge)
    for kind, key, value, file, line, col in ex.facts:
        if kind == 'binding':
            contracts = lookup(file, key, TYPES)
            implementations = lookup(file, value, TYPES)
            if len(contracts) == 1:
                bindings[contracts[0]['id']].append((implementations, file, line, col))
        elif kind in {'route', 'consumer'}:
            label = key if kind == 'route' else 'topic ' + key
            endpoint = ex.node(file, by_id[file_ids[file]]['corpus'],
                               label, kind, line, line, column=col)
            if value in by_id:
                targets = [value]
            else:
                handlers = lookup(file, value, MEMBERS)
                local = [n for n in handlers if n['file'] == file]
                targets = [n['id'] for n in local or handlers]
            ex.edge(file_ids[file], endpoint, 'contains', file, line)
            link(endpoint, targets, 'handles', value, file, line, col, 'registration_hint')
            registrations[kind, key].append(endpoint)
    for kind, key, source, file, line, col in ex.facts:
        if kind in {'request', 'publish'}:
            http = kind == 'request'
            targets = registrations['route' if http else 'consumer', key]
            link(source, targets, 'http' if http else 'publishes', key, file, line, col,
                 'route_hint' if http else 'topic_hint')
    for base in sorted(bases.keys() | bindings.keys()):
        if base in bindings:
            records = bindings[base]
            targets = [n['id'] for group, *_ in records for n in group]
            _, file, line, col = records[0]
            if len(records) > 1 and any(not group for group, *_ in records):
                # A missing registration must not promote the sole indexed target.
                targets = []
            link(base, targets, 'binds', by_id[base]['label'], file, line, col, 'di_hint')
            hint = 'di_hint'
        else:
            records = bases[base]
            targets = [edge['source'] for edge in records]
            file, line, col = records[0]['file'], records[0]['line'], records[0]['column']
            hint = 'override_hint'
        for name, methods in members[base].items():
            if len(methods) > 1:
                continue  # A name alone cannot select an overloaded contract.
            choices = [method for target in targets for method in members[target].get(name, [])]
            if len(set(targets)) > 1 and len(set(choices)) < 2:
                continue
            if not choices:
                continue
            for method in methods:
                link(method, choices, 'dispatches', name, file, line, col, hint)
