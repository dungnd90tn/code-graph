"""Syntax evidence only: extract declarations, then resolve candidates globally."""
from . import imports, languages, links, native
import ast
from collections import defaultdict
import hashlib
import importlib
from pathlib import Path
import re

CODE_SUFFIXES = native.SUFFIXES | languages.GRAMMARS.keys() | {'.py', '.cs', '.razor', '.cshtml', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx',
                 '.go', '.rs', '.java', '.kt', '.rb', '.php', '.swift',
                 '.sql', '.sh', '.json', '.toml', '.xml', '.csproj', '.vue', '.svelte'}
DOC_SUFFIXES = {'.md', '.mdx', '.rst', '.txt', '.html', '.htm'}
DECLARATIONS = {
    'class_declaration', 'interface_declaration', 'struct_declaration', 'record_declaration',
    'enum_declaration', 'method_declaration', 'constructor_declaration', 'property_declaration',
    'function_declaration', 'generator_function_declaration', 'method_definition',
    'type_alias_declaration', 'function_signature', 'method_signature', 'local_function_statement',
}


def identifier(*parts):
    return 'n' + hashlib.sha256('\0'.join(map(str, parts)).encode()).hexdigest()[:24]


def walk(node):
    stack = [node]
    while stack:
        item = stack.pop()
        yield item
        stack.extend(reversed(item.named_children))


class Extractor:
    def __init__(self, encoding='auto', include_dirs=(), header_language='cpp'):
        self.encoding = encoding
        self.include_dirs = include_dirs
        self.header_language = header_language
        self.nodes = []
        self.edges = []
        self.pending = []
        self.facts = []
        self.diagnostics = []
        self.parsers = {}

    def node(self, file, corpus, label, kind, line=1, end_line=1, qualified='', signature='', column=0, **attrs):
        key = identifier(file, kind, qualified or label, line, column, signature)
        self.nodes.append({'id': key, 'file': file, 'corpus': corpus, 'label': label, 'kind': kind,
                           'line': line, 'end_line': end_line, 'qualified': qualified, 'signature': signature, **attrs})
        return key

    def edge(self, source, target, relation, file, line, **attrs):
        self.edges.append({'source': source, 'target': target, 'relation': relation, 'file': file, 'line': line, **attrs})

    def fact(self, kind, key, value, file, line, column):
        self.facts.append((kind, key, value, file, line, column))

    def reference(self, owner, target, relation, file, line, column=0):
        if target:
            self.pending.append((owner, target, relation, file, line, column))

    def file(self, file, corpus, data):
        if native.supports(file):
            text, encoding = native.decode(data, self.encoding)
            suffix = Path(file).suffix
            language = 'c' if suffix == '.c' else self.header_language if suffix == '.h' else 'cpp'
            key = self.node(file, corpus, Path(file).name, 'file', end_line=max(1, text.removesuffix('\n').count('\n') + 1),
                            metadata={'encoding': encoding, 'language': language})
            native.parse(self, file, corpus, text, key, language)
            return key
        text = data.decode('utf-8-sig', errors='replace')
        key = self.node(file, corpus, Path(file).name, 'file', end_line=max(1, len(text.splitlines())))
        suffix = Path(file).suffix.lower()
        if suffix == '.py':
            self.python(file, corpus, text, key)
        elif suffix in {'.cs', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx'}:
            language = 'c_sharp' if suffix == '.cs' else 'tsx' if suffix == '.tsx' else 'typescript' if suffix == '.ts' else 'javascript'
            self.syntax(file, corpus, text.encode(), key, language)
        elif suffix in languages.GRAMMARS:
            self.syntax(file, corpus, text.encode(), key, languages.GRAMMARS[suffix])
        elif suffix in languages.EMBEDDED:
            languages.embedded(self, file, corpus, text, key, suffix in languages.WEB)
        elif suffix == '.sql':
            languages.sql(self, file, corpus, text, key)
        return key

    def python(self, file, corpus, text, file_id):
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            self.diagnostics.append({'file': file, 'line': exc.lineno, 'error': 'Python syntax error'})
            return
        lines = text.splitlines()

        def name(node):
            if isinstance(node, ast.Name):
                return node.id
            if isinstance(node, ast.Attribute):
                return '.'.join(filter(None, [name(node.value), node.attr]))
            if isinstance(node, ast.Call):
                return name(node.func)
            if isinstance(node, ast.Subscript):
                return name(node.value)
            return ''

        decorators = set()

        def visit(node, owner, qualified, bindings):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        bindings[target.id] = name(node.value.func) if isinstance(node.value, ast.Call) else ''
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                bindings[node.target.id] = name(node.annotation)
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = '.'.join(filter(None, [qualified, node.name]))
                bindings = bindings.copy()
                if not isinstance(node, ast.ClassDef):
                    for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                        bindings[arg.arg] = name(arg.annotation)
                declaration_line = min([node.lineno] + [d.lineno for d in node.decorator_list])
                signature = lines[node.lineno - 1].strip()[:500]
                child = self.node(file, corpus, node.name, 'class' if isinstance(node, ast.ClassDef) else 'function',
                                  declaration_line, node.end_lineno, qualified, signature,
                                  summary=(ast.get_docstring(node) or '')[:320])
                self.edge(owner, child, 'contains', file, node.lineno)
                owner = child
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Call) and links.python_call(
                            self, decorator, name(decorator.func), child, file, decorator=True):
                        decorators.add(decorator)
                if isinstance(node, ast.ClassDef):
                    for base in node.bases:
                        self.reference(owner, name(base), 'inherits', file, node.lineno)
            elif isinstance(node, ast.Call):
                callee = name(node.func)
                receiver, dot, member = callee.partition('.')
                if dot and bindings.get(receiver):
                    callee = bindings[receiver] + '.' + member
                if node not in decorators and not links.python_call(self, node, name(node.func), owner, file):
                    if isinstance(node.func, ast.Call) and name(node.func.func) == 'getattr':
                        args = node.func.args
                        if len(args) == 2 and isinstance(args[1], ast.Constant) and isinstance(args[1].value, str) and args[1].value.isidentifier():
                            target = name(args[0])
                            self.reference(owner, bindings.get(target) or target, 'references', file, node.lineno)
                            self.reference(owner, (bindings.get(target) or target) + '.' + args[1].value,
                                           'reflects', file, node.lineno, node.col_offset)
                    else:
                        self.reference(owner, callee, 'calls', file, node.lineno, node.col_offset)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split('.')[0]
                    if owner == file_id:
                        self.fact('import', local, [alias.name if alias.asname else local, ''], file, node.lineno, node.col_offset)
                    self.reference(owner, alias.asname or alias.name, 'imports', file, node.lineno)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    local = alias.asname or alias.name
                    if owner == file_id and local != '*':
                        self.fact('import', local, ['.' * node.level + (node.module or ''), alias.name], file, node.lineno, node.col_offset)
                    self.reference(owner, local, 'imports', file, node.lineno)
            for child in ast.iter_child_nodes(node):
                visit(child, owner, qualified, bindings)
        visit(tree, file_id, '', {})

    def parser(self, language):
        if language not in self.parsers:
            try:
                from tree_sitter import Language, Parser
                module = importlib.import_module('tree_sitter_typescript' if language in {'typescript', 'tsx'} else 'tree_sitter_' + language)
                factory = getattr(module, 'language_' + language) if language in {'typescript', 'tsx', 'php'} else module.language
                self.parsers[language] = Parser(Language(factory()))
            except ImportError as exc:
                raise ValueError(f"Parser for {language} unavailable. Install code-graph-agent[parsers].") from exc
        return self.parsers[language]

    def syntax(self, file, corpus, data, file_id, language, line_offset=0, component=""):
        root = self.parser(language).parse(data).root_node
        if root.has_error:
            errors = sorted({n.start_point.row + 1 + line_offset for n in walk(root) if n.is_error or n.is_missing})
            self.diagnostics.append({'file': file, 'lines': errors[:20], 'error': language + ' syntax error'})
        raw = lambda n: data[n.start_byte:n.end_byte].decode('utf-8', errors='replace') if n is not None else ''
        owners = {}
        qualified_names = {}
        namespaces = [raw(n.child_by_field_name('name')) for n in root.named_children if n.type == 'file_scoped_namespace_declaration']
        namespace = component or '.'.join(namespaces)

        def owner(item):
            parent = item.parent
            namespaces = []
            while parent is not None:
                if parent.id in owners:
                    return owners[parent.id], qualified_names.get(parent.id, '')
                if parent.type == 'namespace_declaration':
                    namespaces.append(raw(parent.child_by_field_name('name')))
                parent = parent.parent
            return file_id, '.'.join(reversed(namespaces)) or namespace

        for item in walk(root):
            arrow = item.type == 'variable_declarator' and item.child_by_field_name('value') is not None and item.child_by_field_name('value').type in {'arrow_function', 'function_expression', 'generator_function'}
            if component and item.type == 'class_declaration' and raw(item.child_by_field_name('name')) == 'RazorBlock':
                owners[item.id], qualified_names[item.id] = file_id, component
                continue
            if item.type == 'impl_item':
                qualified_names[item.id] = raw(item.child_by_field_name('type')).split('<')[0]
                owners[item.id] = file_id
                continue
            kind = languages.DECLS.get(item.type, item.type)
            if language == 'swift' and item.type == 'class_declaration' and any(c.type == 'struct' for c in item.children):
                kind = 'struct'
            if item.type == 'type_spec':
                underlying = item.child_by_field_name('type')
                kind = {'struct_type': 'struct', 'interface_type': 'interface'}.get(
                    underlying.type if underlying else '', 'type_alias')
            elif item.type not in DECLARATIONS and item.type not in languages.DECLS and not arrow:
                continue
            name_node = item.child_by_field_name('name')
            if not name_node and item.type != 'init_declaration':
                continue
            label = raw(name_node) or 'init'
            parent, parent_name = owner(item)
            receiver = item.child_by_field_name('receiver')
            if language == 'go' and receiver:
                parent_name = next((raw(n) for n in walk(receiver) if n.type == 'type_identifier'), '')
            qualified = '.'.join(filter(None, [parent_name, label]))
            parameters = item.child_by_field_name('parameters')
            if arrow:
                parameters = item.child_by_field_name('value').child_by_field_name('parameters')
            signature = label + raw(parameters)
            line = item.start_point.row + 1 + line_offset
            end_line = item.end_point.row + (1 if item.end_point.column else 0) + line_offset
            child = self.node(file, corpus, label, 'function' if arrow else kind,
                              line, max(line, end_line), qualified, signature[:500], column=item.start_point.column)
            if language == 'c_sharp' and item.type == 'method_declaration':
                links.dotnet_handler(self, item, raw, child, file, line_offset)
            owners[item.id] = child; qualified_names[item.id] = qualified
            self.edge(parent, child, 'contains', file, line)
        callbacks = {}
        for item in walk(root):
            if item.type not in {'arrow_function', 'function_expression', 'lambda_expression'}:
                continue
            arg = item.parent if item.parent.type == 'argument' else item
            args = arg.parent
            if args.type not in {'arguments', 'argument_list'} or len(args.named_children) != 2 or args.named_children[1] != arg:
                continue
            callee = raw(args.parent.child_by_field_name('function'))
            if not re.fullmatch(r'(?:app|router|api|endpoints)\.(?:map)?(?:get|post|put|delete|patch|head|options)|[\w.]+\.(?:on|subscribe)', callee, re.I):
                continue
            parent, _ = owner(item)
            line = item.start_point.row + 1 + line_offset
            label = f'handler@{line}:{item.start_point.column}'
            child = self.node(file, corpus, label, 'function', line, item.end_point.row + 1 + line_offset,
                              label, column=item.start_point.column)
            callbacks[arg.id] = owners[item.id] = child
            qualified_names[item.id] = label
            self.edge(parent, child, 'contains', file, line)
        bindings = {}
        for item in walk(root):
            if item.type not in {'variable_declarator', 'parameter', 'formal_parameter', 'required_parameter',
                                 'simple_parameter', 'parameter_declaration',
                                 'public_field_definition', 'property_declaration', 'field_definition'}:
                continue
            var = item.child_by_field_name('name') or item.child_by_field_name('pattern')
            declared = item.child_by_field_name('type')
            if item.type == 'variable_declarator' and not declared:
                declared = item.parent.child_by_field_name('type')
            created = next((c for c in item.named_children if c.type in {'new_expression', 'object_creation_expression'}), None)
            if created and (not declared or raw(declared) == 'var'):
                declared = created.child_by_field_name('type') or created.child_by_field_name('constructor')
            if declared and var:
                variable = raw(var).lstrip('$') if language == 'php' else raw(var)
                declared_type = raw(declared).lstrip(': ').rstrip('?')
                if language == 'go':
                    declared_type = declared_type.lstrip('*')
                bindings[owner(item)[0], variable] = declared_type

        def typed_target(item, target):
            receiver, dot, member = target.removeprefix('this.').rpartition('.')
            if not dot:
                return target
            parent = item.parent
            while parent:
                declared = bindings.get((owners.get(parent.id), receiver))
                if declared:
                    return declared + '.' + member
                parent = parent.parent
            return target

        for item in walk(root):
            parent, _ = owner(item)
            line = item.start_point.row + 1 + line_offset
            if item.type == 'export_statement':
                imports.record_export(self, item, raw, file, line)
            elif item.type in languages.CALLS:
                if language in {'ruby', 'bash'} and parent == file_id and imports.script_load(
                        self, item, raw, file, file_id, language, line):
                    continue
                callee = item.child_by_field_name(languages.CALLS[item.type])
                receiver = (item.child_by_field_name('object') or item.child_by_field_name('receiver')
                            or item.child_by_field_name('scope'))
                name = raw(callee)
                if receiver and re.fullmatch(r'[\w$]+', raw(receiver)):
                    name = raw(receiver).lstrip('$') + '.' + name
                self.reference(parent, typed_target(item, name), 'calls', file, line, item.start_point.column)
            elif item.type in {'jsx_opening_element', 'jsx_self_closing_element'}:
                tag = raw(item.child_by_field_name('name'))
                if tag[:1].isupper():
                    self.reference(parent, tag, 'renders', file, line, item.start_point.column)
            elif item.type in {'invocation_expression', 'call_expression', 'object_creation_expression', 'new_expression'}:
                target = item.child_by_field_name('function') or item.child_by_field_name('constructor') or item.child_by_field_name('type')
                if not target and item.named_children and language in {'swift', 'kotlin', 'php'}:
                    target = item.named_children[0]
                if language in {'javascript', 'tsx', 'typescript', 'c_sharp'} and links.syntax_call(
                        self, item, raw, raw(target), parent, file, line, callbacks):
                    continue
                # Restrict targets to symbolic names; dynamic receiver expressions are unresolved.
                target_text = raw(target).replace('::', '.').replace('?.', '.')
                if not re.fullmatch(r'[\w.$<>?,\s]+', target_text):
                    members = [n for n in walk(target) if n.type in {'identifier', 'property_identifier', 'type_identifier'}] if target else []
                    target_text = raw(members[-1]) if members else ''
                self.reference(parent, typed_target(item, target_text), 'constructs' if item.type in {'object_creation_expression', 'new_expression'} else 'calls', file, line, item.start_point.column)
            elif item.type in {'using_directive', 'import_statement', 'import_spec', 'import_declaration',
                               'import', 'package_declaration', 'package_header', 'use_declaration',
                               'namespace_definition', 'namespace_use_clause'}:
                imports.record(self, item, raw, file, file_id, language, line)
            elif item.type in languages.BASES:
                if item.type == 'class_heritage' and any(c.type in languages.BASES for c in item.named_children):
                    continue
                # Generic arguments and base constructor arguments are not base classes.
                pending = list(item.named_children)
                while pending:
                    node = pending.pop()
                    if node.type in {'identifier', 'type_identifier', 'name', 'constant'}:
                        self.reference(parent, raw(node), 'inherits', file, line)
                    elif node.type in {'qualified_name', 'scoped_type_identifier', 'member_expression'}:
                        self.reference(parent, raw(node), 'inherits', file, line)
                    elif node.type not in {'type_argument_list', 'type_arguments', 'argument_list',
                                           'value_arguments', 'arguments'}:
                        pending.extend(node.named_children)
            elif item.type in {'type_identifier', 'generic_name'}:
                target = raw(item.child_by_field_name('name') or item)
                self.reference(parent, re.sub(r'<.*>', '', target), 'references', file, line)

    def finish(self):
        # Global classification must not mutate cached per-file facts.
        self.nodes = [dict(node) for node in self.nodes]
        index = native.Index(self.nodes, self.include_dirs)
        index.link_methods(self)
        declarations = defaultdict(list)
        by_id = {n['id']: n for n in self.nodes}
        for node in self.nodes:
            if not native.supports(node['file']) and node['kind'] not in {'file', 'document', 'section', 'external'}:
                declarations[languages.family(node['file']), node['label']].append(node)
        for node in self.nodes:
            family = languages.family(node['file'])
            if family in {'go', 'rust'} and '.' in node.get('qualified', ''):
                container = node['qualified'].rsplit('.', 1)[0]
                types = [n for n in declarations[family, container] if n['kind'] in languages.TYPES]
                if family == 'go':
                    types = [n for n in types if Path(n['file']).parent == Path(node['file']).parent]
                elif len(types) > 1:
                    types = [n for n in types if n['file'] == node['file']]
                if len(types) == 1 and types[0]['kind'] == 'struct':
                    self.edge(types[0]['id'], node['id'], 'contains', node['file'], node['line'],
                              resolution='unique_syntax_candidate')
        modules = imports.Index(self.nodes, self.facts)
        unresolved = {}
        for owner, target, relation, file, line, column in self.pending:
            imported = modules.resolve(file, target)
            if native.supports(file):
                candidates = index.resolve(by_id[owner], file, target, relation)
            else:
                simple = re.sub(r'<.*>', '', target).rsplit('.', 1)[-1]
                family = languages.family(file)
                candidates = declarations.get((family, simple), [])
                if relation in {'inherits', 'constructs'}:
                    candidates = [n for n in candidates if n['kind'] in languages.TYPES]
                if family == 'go' and imported is None:
                    # Receivers can have methods in a separate file of the same package.
                    candidates = [n for n in candidates if Path(n['file']).parent == Path(file).parent]
                scope = by_id[owner].get('qualified', '').rpartition('.')[0]
                scoped = [n for n in candidates if scope and n.get('qualified') == scope + '.' + simple
                          and target in {simple, 'self.' + simple, 'this.' + simple, 'cls.' + simple}]
                qualified = [n for n in candidates if '.' in target and
                             (n.get('qualified') == target or n.get('qualified', '').endswith('.' + target))]
                if family == 'rust' and target.startswith(('self.', 'Self.')):
                    scoped = [n for n in candidates if n['file'] == file and n.get('qualified') == scope + '.' + simple]
                local = [n for n in candidates if n['file'] == file]
                candidates = scoped or qualified or local or candidates
                if family == '.sql' and '.' in target:
                    # Never silently redirect an explicit schema to a namesake.
                    candidates = qualified
                if relation == 'calls' and file in modules.loaded and not any(n['file'] == file for n in candidates):
                    loaded = [n for n in candidates if n['file'] in modules.loaded[file]]
                    if loaded:
                        imported = loaded
                if imported is not None:
                    candidates = imported
                    if relation in {'inherits', 'constructs'}:
                        candidates = [n for n in candidates if n['kind'] in languages.TYPES]
                    elif relation in {'calls', 'renders'}:
                        candidates = [n for n in candidates if n['kind'] != 'file']
                if relation == 'reflects':
                    matches = qualified if imported is None else imported
                    candidates = [n for n in matches if n['kind'] in links.MEMBERS]
                if relation == 'calls' and family == 'dotnet':
                    # Constructor declarations share the class name.
                    candidates = [n for n in candidates if n['kind'] not in languages.TYPES]
                if family == '.sql' and relation == 'calls':
                    candidates = [n for n in candidates if n['kind'] in {'procedure', 'function'}]
            if len(candidates) == 1:
                destination = candidates[0]['id']
                resolution = 'regex_hint' if file.lower().endswith('.sql') else 'unique_syntax_candidate'
                if imported is not None:
                    resolution = 'import_candidate'
                if relation == 'reflects':
                    resolution = 'reflection_hint'
            else:
                destination = identifier('unresolved', file, relation, target, *(n['id'] for n in candidates))
                resolution = 'ambiguous' if candidates else 'external_or_unresolved'
                if destination not in unresolved:
                    unresolved[destination] = {'id': destination, 'label': target, 'kind': 'external',
                                               'metadata': {'candidate_count': len(candidates)}}
            self.edge(owner, destination, relation, file, line, resolution=resolution,
                      column=column,
                      candidates=[n['id'] for n in candidates] if len(candidates) > 1 else [])
        self.nodes.extend(unresolved.values())
        by_id.update(unresolved)
        links.connect(self, by_id, declarations, modules)
        # Preserve distinct call sites, remove repeated AST references at the same site.
        unique = {tuple((k, repr(v)) for k, v in sorted(edge.items())): edge for edge in self.edges}
        return self.nodes, list(unique.values())
