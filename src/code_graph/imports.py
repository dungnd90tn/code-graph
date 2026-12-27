"""Resolve explicit imports against indexed declarations without loading project code."""
from collections import defaultdict
from pathlib import PurePosixPath
import posixpath
import re

from .languages import family


def rust_module(file):
    path = PurePosixPath(file)
    return path.parent if path.stem in {'mod', 'main', 'lib'} else path.with_suffix('')


def rust_uses(node, raw, prefix=''):
    """Flatten Rust use trees, retaining aliases and nested groups."""
    if node is None:
        return
    if node.type == 'scoped_use_list':
        path = raw(node.child_by_field_name('path'))
        yield from rust_uses(node.child_by_field_name('list'), raw, prefix + path + '::')
    elif node.type == 'use_list':
        for child in node.named_children:
            yield from rust_uses(child, raw, prefix)
    elif node.type in {'identifier', 'self', 'scoped_identifier', 'use_as_clause'}:
        path = raw(node.child_by_field_name('path')) if node.type == 'use_as_clause' else raw(node)
        full = (prefix + path).removesuffix('::self')
        yield raw(node.child_by_field_name('alias')) or full.split('::')[-1], full


def script_load(ex, item, raw, file, file_id, language, line):
    """Recognize literal local loads without executing Ruby or shell code."""
    if language == 'ruby':
        match = re.fullmatch(r"""require_relative\s*\(?\s*(['"])([\w./-]+)\1\s*\)?""", raw(item))
    else:
        match = re.fullmatch(r"""(?:source|\.)\s+(['"]?)(\.\.?/[\w./-]+)\1""", raw(item))
    if not match:
        return False
    path = posixpath.normpath(posixpath.join(posixpath.dirname(file), match[2]))
    if language == 'ruby' and not path.endswith('.rb'):
        path += '.rb'
    ex.fact('load', path, '', file, line, item.start_point.column)
    ex.reference(file_id, path, 'imports', file, line, item.start_point.column)
    return True


def record(ex, item, raw, file, file_id, language, line):
    """Keep source-level bindings in extraction fragments, never resolved IDs."""
    field = item.child_by_field_name

    def bind(alias, module, symbol=''):
        ex.fact('import', alias, [module, symbol], file, line, item.start_point.column)
        ex.reference(file_id, alias, 'imports', file, line, item.start_point.column)

    if item.type == 'import_statement' and language in {'javascript', 'typescript', 'tsx'}:
        module = raw(field('source'))[1:-1]
        for clause in item.named_children:
            if clause.type != 'import_clause':
                continue
            for entry in clause.named_children:
                if entry.type == 'identifier':
                    bind(raw(entry), module, 'default')
                elif entry.type == 'namespace_import':
                    bind(raw(entry.named_children[-1]), module)
                elif entry.type == 'named_imports':
                    for spec in entry.named_children:
                        if spec.type == 'import_specifier':
                            name = raw(spec.child_by_field_name('name'))
                            bind(raw(spec.child_by_field_name('alias')) or name, module, name)
    elif language == 'rust' and item.type == 'use_declaration' and item.parent.type == 'source_file':
        for alias, path in rust_uses(field('argument'), raw):
            if alias != '_':
                bind(alias, path.replace('::', '.'))
    elif language == 'php':
        if item.type == 'namespace_definition':
            ex.fact('package', raw(field('name')), '', file, line, 0)
        elif item.type == 'namespace_use_clause' and item.parent.type == 'namespace_use_declaration' and item.named_children:
            path = raw(item.named_children[0]).lstrip('\\')
            module, _, name = path.rpartition('\\')
            bind(raw(field('alias')) or name, module, name)
    elif language == 'swift' and item.type == 'import_declaration':
        match = re.fullmatch(r'import\s+(?:(?:func|class|struct|enum|protocol)\s+)?(\w+)(?:\.(\w+))?', raw(item))
        if match:
            bind(match[2] or match[1], match[1], match[2] or '')
    elif language == 'go' and item.type == 'import_spec':
        module = raw(field('path'))[1:-1]
        alias = raw(field('name')) or posixpath.basename(module)
        if alias not in {'_', '.'}:
            bind(alias, module)
    elif language in {'java', 'kotlin'}:
        if item.type in {'package_declaration', 'package_header'}:
            ex.fact('package', raw(item.named_children[0]), '', file, line, 0)
        elif item.type in {'import_declaration', 'import'}:
            match = re.fullmatch(r'import\s+(?:static\s+)?([\w.]+)\.(\w+)(?:\s+as\s+(\w+))?;?', raw(item))
            if match:
                bind(match[3] or match[2], match[1], match[2])
    elif item.type == 'using_directive':
        match = re.fullmatch(r'using\s+(\w+)\s*=\s*([\w.]+);', raw(item))
        if match:
            bind(match[1], '', match[2])
        else:
            ex.reference(file_id, raw(item).removeprefix('using ').rstrip(';'), 'imports', file, line)


def record_export(ex, item, raw, file, line):
    """Record named and default ES exports, including explicit re-exports."""
    source = raw(item.child_by_field_name('source'))[1:-1]
    default = any(c.type == 'default' for c in item.children)

    def add(public, local):
        if local:
            ex.fact('export', public, [source, local], file, line, item.start_point.column)

    declaration = item.child_by_field_name('declaration') or item.child_by_field_name('value')
    if declaration:
        if declaration.type in {'lexical_declaration', 'variable_declaration'}:
            for var in declaration.named_children:
                name = raw(var.child_by_field_name('name'))
                add(name, name)
        else:
            name = declaration.child_by_field_name('name') or declaration
            if name.type in {'identifier', 'type_identifier'}:
                add('default' if default else raw(name), raw(name))
    for clause in item.named_children:
        if clause.type == 'export_clause':
            for spec in clause.named_children:
                local = raw(spec.child_by_field_name('name'))
                add(raw(spec.child_by_field_name('alias')) or local, local)


class Index:
    def __init__(self, nodes, facts):
        self.bindings = defaultdict(list)
        self.modules = defaultdict(list)
        self.symbols = defaultdict(list)
        self.exports = defaultdict(list)
        self.dotnet = defaultdict(list)
        self.loaded = defaultdict(set)
        self.components = {}
        packages = {}
        for kind, key, value, file, *_ in facts:
            if kind == 'import':
                self.bindings[file, key].append(value)
            elif kind == 'package':
                # Multiple PHP namespace blocks need per-declaration scopes.
                packages[file] = key if file not in packages or packages[file] == key else None
            elif kind == 'export':
                self.exports[file, key].append(value)
            elif kind == 'load':
                self.loaded[file].add(key)
        for node in nodes:
            file = node['file']
            if node['kind'] != 'file':
                if node['kind'] == 'component':
                    self.components[file] = node
                if node.get('qualified'):
                    self.symbols[file, node['qualified']].append(node)
                    if family(file) == 'dotnet':
                        self.dotnet[node['qualified']].append(node)
                continue
            lang = family(file)
            path = PurePosixPath(file)
            if lang == '.py':
                stem = str(path.with_suffix(''))
                for key in {stem, stem.removesuffix('/__init__')}:
                    self.modules[lang, key].append(node)
                    if key.startswith('src/'):
                        self.modules[lang, key[4:]].append(node)
            elif lang == 'web':
                stem = str(path.with_suffix(''))
                for key in {file, stem, stem.removesuffix('/index')}:
                    self.modules[lang, key].append(node)
            elif lang == 'go':
                self.modules[lang, str(path.parent)].append(node)
            elif lang == 'rust':
                self.modules[lang, str(rust_module(file))].append(node)
            elif lang == 'swift':
                self.modules[lang, path.parent.name].append(node)
            elif lang in {'bash', 'ruby'}:
                self.modules[lang, file].append(node)
            elif lang == 'php':
                self.modules[lang, packages.get(file, '')].append(node)
            elif file in packages:
                self.modules[lang, packages[file]].append(node)

    def web(self, file, module, member):
        # Resolve only explicit exports. A cycle or external package leaves the
        # reference unresolved instead of guessing from a repository-wide name.
        pending = [(file, module, member)]
        seen = set()
        while pending:
            origin, spec, name = pending.pop()
            if (origin, spec, name) in seen or not spec.startswith(('./', '../')):
                continue
            seen.add((origin, spec, name))
            path = posixpath.normpath(posixpath.join(posixpath.dirname(origin), spec))
            if path.endswith('.js') and ('web', path) not in self.modules:
                path = path[:-3]
            for entry in self.modules.get(('web', path), []):
                if not name:
                    yield entry
                    continue
                dest = entry['file']
                if name == 'default' and dest in self.components:
                    yield self.components[dest]
                    continue
                public, dot, rest = name.partition('.')
                for source, local in self.exports.get((dest, public), []):
                    qualified = local + dot + rest
                    if source:
                        pending.append((dest, source, qualified))
                    elif (dest, local) in self.bindings:
                        for specifier, symbol in self.bindings[dest, local]:
                            pending.append((dest, specifier, '.'.join(filter(None, [symbol, rest]))))
                    else:
                        yield from self.symbols.get((dest, qualified), [])

    def resolve(self, file, target):
        """None means no binding. Empty means explicit import with no indexed match."""
        alias, _, rest = target.partition('.')
        bindings = self.bindings.get((file, alias))
        if file in self.loaded and target in self.loaded[file]:
            return self.modules.get((family(file), target), [])
        if file.endswith('.rs') and alias in {'crate', 'super'} and rest:
            bindings = [(alias, '')]
        if not bindings:
            return None
        lang = family(file)
        found = {}
        for module, symbol in bindings:
            member = '.'.join(filter(None, [symbol, rest]))
            if lang == '.py':
                levels = len(module) - len(module.lstrip('.'))
                path = module[levels:].replace('.', '/')
                if levels:
                    path = posixpath.normpath(posixpath.join(posixpath.dirname(file), '../' * (levels - 1), path))
                paths = [(path, member)]
                if symbol:
                    paths.append((posixpath.normpath(posixpath.join(path, symbol)), rest))
                elif rest:
                    # import pkg.mod followed by pkg.mod.function()
                    pieces = rest.split('.')
                    for i in range(1, len(pieces) + 1):
                        paths.append((posixpath.join(path, *pieces[:i]), '.'.join(pieces[i:])))
            elif lang == 'rust':
                parts = module.split('.') + (rest.split('.') if rest else [])
                base = rust_module(file)
                if parts[0] not in {'super', 'self'}:
                    base = next((p for p in (base, *base.parents) if p.name == 'src'), PurePosixPath('.'))
                if parts[0] in {'crate', 'self'}:
                    parts.pop(0)
                while parts and parts[0] == 'super':
                    base = base.parent
                    parts.pop(0)
                paths = [(str(base.joinpath(*parts[:i])), '.'.join(parts[i:]))
                         for i in range(len(parts) + 1)]
            elif lang == 'web':
                for node in self.web(file, module, member):
                    found[node['id']] = node
                continue
            elif lang == 'dotnet':
                for node in self.dotnet.get(member, []):
                    found[node['id']] = node
                continue
            elif lang == 'go':
                # Match the longest indexed directory suffix of a Go module path.
                parts = module.split('/')
                path = next(('/'.join(parts[i:]) for i in range(len(parts))
                             if (lang, '/'.join(parts[i:])) in self.modules), None)
                paths = [(path, member)]
            else:
                paths = [(module, member)]
                if lang in {'java', 'kotlin'} and '.' in module:
                    package, _, container = module.rpartition('.')
                    paths.append((package, container + '.' + member))
            for path, qualified in paths:
                for entry in self.modules.get((lang, path), []):
                    dest = entry['file']
                    matches = self.symbols.get((dest, qualified), []) if qualified else [entry]
                    for node in matches:
                        found[node['id']] = node
        return list(found.values())
