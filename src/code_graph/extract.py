"""Syntax evidence only: extract declarations, then resolve candidates globally."""
from . import native
import ast
from collections import defaultdict
import hashlib
import importlib
from pathlib import Path
import re

CODE_SUFFIXES = native.SUFFIXES | {'.py', '.cs', '.razor', '.cshtml', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx',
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
        self.diagnostics = []
        self.parsers = {}

    def node(self, file, corpus, label, kind, line=1, end_line=1, qualified='', signature='', column=0, **attrs):
        key = identifier(file, kind, qualified or label, line, column, signature)
        self.nodes.append({'id': key, 'file': file, 'corpus': corpus, 'label': label, 'kind': kind,
                           'line': line, 'end_line': end_line, 'qualified': qualified, 'signature': signature, **attrs})
        return key

    def edge(self, source, target, relation, file, line, **attrs):
        self.edges.append({'source': source, 'target': target, 'relation': relation, 'file': file, 'line': line, **attrs})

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
        elif suffix in {'.razor', '.cshtml'}:
            self.razor(file, corpus, text, key)
        elif suffix == '.sql':
            for match in re.finditer(r'\bCREATE\s+(?:OR\s+REPLACE\s+)?(TABLE|VIEW|FUNCTION|PROCEDURE)\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w."`]+)', text, re.I):
                line = text.count('\n', 0, match.start()) + 1
                child = self.node(file, corpus, match[2], match[1].lower(), line, line,
                                  metadata={'evidence': 'regex'})
                self.edge(key, child, 'contains', file, line, resolution='regex_hint')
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

        def visit(node, owner, qualified):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = '.'.join(filter(None, [qualified, node.name]))
                declaration_line = min([node.lineno] + [d.lineno for d in node.decorator_list])
                signature = lines[node.lineno - 1].strip()[:500]
                child = self.node(file, corpus, node.name, 'class' if isinstance(node, ast.ClassDef) else 'function',
                                  declaration_line, node.end_lineno, qualified, signature,
                                  summary=(ast.get_docstring(node) or '')[:320])
                self.edge(owner, child, 'contains', file, node.lineno)
                owner = child
                if isinstance(node, ast.ClassDef):
                    for base in node.bases:
                        self.reference(owner, name(base), 'inherits', file, node.lineno)
            elif isinstance(node, ast.Call):
                self.reference(owner, name(node.func), 'calls', file, node.lineno, node.col_offset)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.reference(owner, alias.name, 'imports', file, node.lineno)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    self.reference(owner, '.'.join(filter(None, [node.module, alias.name])), 'imports', file, node.lineno)
            for child in ast.iter_child_nodes(node):
                visit(child, owner, qualified)
        visit(tree, file_id, '')

    def parser(self, language):
        if language not in self.parsers:
            try:
                from tree_sitter import Language, Parser
                module = importlib.import_module('tree_sitter_typescript' if language in {'typescript', 'tsx'} else 'tree_sitter_' + language)
                factory = getattr(module, 'language_' + language) if language in {'typescript', 'tsx'} else module.language
                self.parsers[language] = Parser(Language(factory()))
            except ImportError as exc:
                raise ValueError(f"Parser for {language} unavailable. Install code-graph-agent[parsers].") from exc
        return self.parsers[language]

    def syntax(self, file, corpus, data, file_id, language, line_offset=0):
        root = self.parser(language).parse(data).root_node
        if root.has_error:
            errors = sorted({n.start_point.row + 1 + line_offset for n in walk(root) if n.is_error or n.is_missing})
            self.diagnostics.append({'file': file, 'lines': errors[:20], 'error': language + ' syntax error'})
        raw = lambda n: data[n.start_byte:n.end_byte].decode('utf-8', errors='replace') if n is not None else ''
        owners = {}
        qualified_names = {}
        namespaces = [raw(n.child_by_field_name('name')) for n in root.named_children if n.type == 'file_scoped_namespace_declaration']
        namespace = '.'.join(namespaces)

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
            if item.type not in DECLARATIONS and not arrow:
                continue
            name_node = item.child_by_field_name('name')
            if name_node is None:
                continue
            label = raw(name_node)
            parent, parent_name = owner(item)
            qualified = '.'.join(filter(None, [parent_name, label]))
            parameters = item.child_by_field_name('parameters')
            if arrow:
                parameters = item.child_by_field_name('value').child_by_field_name('parameters')
            signature = label + raw(parameters)
            line = item.start_point.row + 1 + line_offset
            end_line = item.end_point.row + (1 if item.end_point.column else 0) + line_offset
            child = self.node(file, corpus, label, 'function' if arrow else item.type,
                              line, max(line, end_line), qualified, signature[:500], column=item.start_point.column)
            owners[item.id] = child; qualified_names[item.id] = qualified
            self.edge(parent, child, 'contains', file, line)
        for item in walk(root):
            parent, _ = owner(item)
            line = item.start_point.row + 1 + line_offset
            if item.type in {'invocation_expression', 'call_expression', 'object_creation_expression', 'new_expression'}:
                target = item.child_by_field_name('function') or item.child_by_field_name('constructor') or item.child_by_field_name('type')
                # Restrict targets to symbolic names; dynamic receiver expressions are unresolved.
                target_text = raw(target)
                if not re.fullmatch(r'[\w.$<>?,\s]+', target_text):
                    members = [n for n in walk(target) if n.type in {'identifier', 'property_identifier', 'type_identifier'}] if target else []
                    target_text = raw(members[-1]) if members else ''
                self.reference(parent, target_text, 'constructs' if item.type in {'object_creation_expression', 'new_expression'} else 'calls', file, line, item.start_point.column)
            elif item.type in {'using_directive', 'import_statement'}:
                for node in walk(item):
                    if node.type in {'identifier', 'type_identifier'}:
                        self.reference(file_id, raw(node), 'imports', file, line)
            elif item.type in {'base_list', 'extends_clause', 'class_heritage', 'implements_clause'}:
                for node in walk(item):
                    if node.type in {'identifier', 'type_identifier'}:
                        self.reference(parent, raw(node), 'inherits', file, line)
            elif item.type in {'type_identifier', 'generic_name'}:
                target = raw(item.child_by_field_name('name') or item)
                self.reference(parent, re.sub(r'<.*>', '', target), 'references', file, line)

    def razor(self, file, corpus, text, file_id):
        component = self.node(file, corpus, Path(file).stem, 'component', end_line=max(1, len(text.splitlines())))
        self.edge(file_id, component, 'contains', file, 1)
        # Component references are syntax evidence; embedded C# is explicitly file-level.
        for match in re.finditer(r'<([A-Z][\w.]*)\b|@(?:inject|inherits)\s+([\w.<>]+)', text):
            self.reference(component, match[1] or match[2], 'renders' if match[1] else 'references', file, text.count('\n', 0, match.start()) + 1)

    def finish(self):
        # Global classification must not mutate cached per-file facts.
        self.nodes = [dict(node) for node in self.nodes]
        index = native.Index(self.nodes, self.include_dirs)
        index.link_methods(self)
        declarations = defaultdict(list)
        by_id = {n['id']: n for n in self.nodes}
        for node in self.nodes:
            if not native.supports(node['file']) and node['kind'] not in {'file', 'document', 'section', 'external'}:
                declarations[node['label']].append(node)
        unresolved = {}
        for owner, target, relation, file, line, column in self.pending:
            if native.supports(file):
                candidates = index.resolve(by_id[owner], file, target, relation)
            else:
                simple = re.sub(r'<.*>', '', target).rsplit('.', 1)[-1]
                candidates = declarations.get(simple, [])
                qualified = [n for n in candidates if n.get('qualified') == target or target.endswith('.' + n.get('qualified', '\0'))]
                local = [n for n in candidates if n['file'] == file]
                candidates = qualified or local or candidates
            if len(candidates) == 1:
                destination, resolution = candidates[0]['id'], 'unique_syntax_candidate'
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
        # Preserve distinct call sites, remove repeated AST references at the same site.
        unique = {tuple((k, repr(v)) for k, v in sorted(edge.items())): edge for edge in self.edges}
        return self.nodes, list(unique.values())
