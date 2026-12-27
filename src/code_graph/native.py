"""C and C++ syntax facts, resolved after merging all file fragments."""
from collections import defaultdict
from pathlib import Path
import posixpath
import re

SUFFIXES = {'.c', '.cc', '.cpp', '.cxx', '.h', '.hh', '.hpp', '.hxx', '.inl', '.ipp', '.tpp'}
TYPES = {'class', 'struct'}
CALLABLE = {'function', 'method'}


def supports(file):
    return Path(file).suffix.lower() in SUFFIXES


def decode(data, encoding='auto'):
    if data.startswith(b'\xef\xbb\xbf'):
        encoding = 'utf-8-sig'
    if encoding == 'auto':
        try:
            return data.decode('utf-8'), 'utf-8'
        except UnicodeDecodeError:
            encoding = 'cp1252'
    return data.decode(encoding), encoding


# Some export macros parse successfully as the class name, hiding the real type.
_EXPORT = re.compile(rb'\b(class|struct)([ \t]+)([A-Z_][A-Z0-9_]*_API|AFX_EXT_CLASS|AFX_CLASS_EXPORT|AFX_CLASS_IMPORT)(?=[ \t]+\w)')
_VC = re.compile(
    rb'(?P<literal>//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
    rb'|\b(?:__cdecl|__stdcall|__fastcall|__thiscall|WINAPI|APIENTRY|CALLBACK|'
    rb'PASCAL|STDMETHODCALLTYPE|AFX_EXT_CLASS|AFX_CLASS_EXPORT|AFX_CLASS_IMPORT|afx_msg|'
    rb'__forceinline|_In_|_Out_|_Inout_|_In_opt_|_Out_opt_)\b'
    rb'|\bsealed\b(?=\s*[:{])|(?<=\))\s+abstract\b(?=\s*;)'
    rb'|^[ \t]*(?:DECLARE_(?:DYNAMIC|DYNCREATE|SERIAL|MESSAGE_MAP)|'
    rb'IMPLEMENT_(?:DYNAMIC|DYNCREATE|SERIAL)|BEGIN_MESSAGE_MAP|END_MESSAGE_MAP|'
    rb'ON_(?:WM_\w+|COMMAND|BN_CLICKED|MESSAGE))\s*\([^\n]*?\)[ \t]*;?[ \t]*(?=\r?$|//)',
    re.M | re.S)


def parse(extractor, file, corpus, text, file_id, language):
    data = text.encode()
    parser = extractor.parser(language)
    source = _EXPORT.sub(lambda m: m[1] + m[2] + b' ' * len(m[3]), data)
    root = parser.parse(source).root_node
    if root.has_error:
        source = _VC.sub(lambda m: m[0] if m['literal'] else re.sub(rb'[^\r\n]', b' ', m[0]), source)
        root = parser.parse(source).root_node
        if root.has_error:
            from .extract import walk
            lines = sorted({n.start_point.row + 1 for n in walk(root) if n.is_error or n.is_missing})
            extractor.diagnostics.append({'file': file, 'lines': lines[:20], 'error': language + ' syntax error'})
            return
    if source != data:
        extractor.nodes[-1]['metadata']['vc_compatibility'] = True

    def raw(node):
        return data[node.start_byte:node.end_byte].decode() if node else ''

    def parameter_types(decl):
        # Match a header prototype with its body even if parameter names differ.
        types = []
        for param in decl.child_by_field_name('parameters').named_children:
            if param.type == 'comment':
                continue
            arg = param.child_by_field_name('declarator')
            while arg and arg.type != 'identifier':
                arg = arg.child_by_field_name('declarator')
            spelling = raw(param).split('=', 1)[0]
            if arg:
                spelling = (data[param.start_byte:arg.start_byte] + data[arg.end_byte:param.end_byte]).decode().split('=', 1)[0]
            types.append(' '.join(spelling.split()))
        return types

    bindings = [{}]

    def visit(item, owner, scope, in_type=False):
        kind = item.type
        line, col = item.start_point.row + 1, item.start_point.column
        field = item.child_by_field_name
        if kind in {'compound_statement', 'function_definition'}:
            bindings.append({})
        if kind in {'declaration', 'parameter_declaration'} and len(bindings) > 1:
            for var in item.children_by_field_name('declarator'):
                while var and var.type in {'init_declarator', 'pointer_declarator', 'reference_declarator'}:
                    var = var.child_by_field_name('declarator') or var.named_child(0)
                if var and var.type == 'identifier':
                    bindings[-1][raw(var)] = raw(field('type'))
        if kind == 'preproc_include':
            extractor.reference(file_id, raw(field('path')), 'includes', file, line, col)
            return
        if kind == 'namespace_definition':
            scope = '::'.join(filter(None, (scope, raw(field('name')))))
        elif kind in {'class_specifier', 'struct_specifier'} and field('body'):
            label = raw(field('name'))
            if not label and item.parent.type == 'type_definition':
                label = raw(item.parent.child_by_field_name('declarator'))
            if label:
                scope = '::'.join(filter(None, (scope, label)))
                child = extractor.node(file, corpus, label, kind.split('_')[0], line,
                                       item.end_point.row + 1, scope, column=col)
                extractor.edge(owner, child, 'contains', file, line)
                owner, in_type = child, True
        elif kind == 'base_class_clause':
            for base in item.named_children:
                if base.type in {'type_identifier', 'qualified_identifier', 'template_type'}:
                    extractor.reference(owner, raw(base), 'inherits', file, base.start_point.row + 1,
                                        base.start_point.column)
            return
        elif kind in {'function_definition', 'declaration', 'field_declaration'}:
            for decl in item.children_by_field_name('declarator'):
                while decl and decl.type != 'function_declarator':
                    decl = decl.child_by_field_name('declarator')
                if not decl:
                    continue
                name = decl.child_by_field_name('declarator')
                if not name or name.type == 'parenthesized_declarator':
                    continue  # function pointer variable
                spelling = re.sub(r'\s*::\s*', '::', raw(name))
                qualified = '::'.join(filter(None, (scope, spelling)))
                label = spelling.split('::')[-1]
                definition = kind == 'function_definition'
                attrs = {'definition': definition, 'parameters': parameter_types(decl)}
                child = extractor.node(file, corpus, label, 'method' if in_type else 'function',
                                       line, item.end_point.row + 1, qualified,
                                       (spelling + raw(decl.child_by_field_name('parameters')))[:500],
                                       column=name.start_point.column, metadata=attrs)
                extractor.edge(owner, child, 'contains', file, line)
                if definition:
                    owner = child
        elif kind == 'call_expression':
            fn = field('function')
            receiver = ''
            if fn and fn.type == 'field_expression':
                arg = raw(fn.child_by_field_name('argument'))
                receiver = next((b[arg] for b in reversed(bindings) if arg in b), '')
                fn = fn.child_by_field_name('field')
            if fn and fn.type in {'identifier', 'field_identifier', 'qualified_identifier', 'template_function', 'template_method'}:
                target = raw(fn) if receiver in ('', 'auto') else receiver + '::' + raw(fn)
                extractor.reference(owner, target, 'calls', file, line, col)
        for child in item.named_children:
            visit(child, owner, scope, in_type)
        if kind in {'compound_statement', 'function_definition'}:
            bindings.pop()

    visit(root, file_id, '')


def plain(name):
    while True:
        stripped = re.sub(r'<[^<>]*>', '', name)
        if stripped == name:
            return re.sub(r'\s*::\s*', '::', name).lstrip(':')
        name = stripped


class Index:
    def __init__(self, nodes, include_dirs):
        self.dirs = [d.replace('\\', '/') for d in include_dirs]
        self.files = defaultdict(list)
        self.headers = defaultdict(list)
        self.symbols = defaultdict(list)
        self.types = defaultdict(list)
        for node in nodes:
            if not supports(node['file']):
                continue
            if node['kind'] == 'file':
                self.files[node['file'].casefold()].append(node)
                self.headers[node['label'].casefold()].append(node)
            else:
                self.symbols[node['label']].append(node)
                if node['kind'] in TYPES:
                    self.types[node['qualified']].append(node)

    def link_methods(self, extractor):
        for group in self.symbols.values():
            for node in group:
                if node['kind'] != 'function':
                    continue
                owner = plain(node['qualified']).rpartition('::')[0]
                types = self.types.get(owner, [])
                if types:
                    node['kind'] = 'method'
                    if len(types) == 1:
                        extractor.edge(types[0]['id'], node['id'], 'contains', node['file'], node['line'],
                                       resolution='unique_syntax_candidate')

    def include(self, file, target):
        if not target.startswith(('"', '<')):
            return []
        path = target[1:-1].replace('\\', '/').casefold()
        roots = [posixpath.dirname(file)] if target.startswith('"') else []
        for directory in [*roots, *self.dirs]:
            key = posixpath.normpath(posixpath.join(directory.casefold(), path))
            if key in self.files:
                return self.files[key]
        return [n for n in self.headers.get(posixpath.basename(path), [])
                if n['file'].casefold() == path or n['file'].casefold().endswith('/' + path)]

    def resolve(self, owner, file, target, relation):
        if relation == 'includes':
            return self.include(file, target)
        name = plain(target)
        kinds = TYPES if relation == 'inherits' else CALLABLE
        choices = [n for n in self.symbols.get(name.split('::')[-1], []) if n['kind'] in kinds]
        scope = plain(owner.get('qualified', '')).rpartition('::')[0]
        while scope and not target.startswith('::'):
            matches = [n for n in choices if plain(n['qualified']) == scope + '::' + name]
            if matches:
                choices = matches
                break
            scope = scope.rpartition('::')[0]
        else:
            if '::' in name or target.startswith('::'):
                choices = [n for n in choices if plain(n['qualified']) == name]
        # Prefer implementations over their prototypes, keeping competing overloads visible.
        def signature(node):
            return plain(node['qualified']), tuple(node.get('metadata', {}).get('parameters', ()))

        definitions = {signature(n) for n in choices if n.get('metadata', {}).get('definition')}
        return [n for n in choices if signature(n) not in definitions or n['metadata']['definition']]
