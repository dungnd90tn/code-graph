"""Language families and grammar-specific mappings for symbol navigation."""
from pathlib import Path
import re

GRAMMARS = {'.go': 'go', '.rs': 'rust', '.java': 'java', '.kt': 'kotlin', '.kts': 'kotlin',
            '.swift': 'swift', '.php': 'php', '.rb': 'ruby', '.sh': 'bash', '.bash': 'bash'}
VERSIONS = ('tree-sitter-go', 'tree-sitter-rust', 'tree-sitter-java', 'tree-sitter-kotlin',
            'tree-sitter-swift', 'tree-sitter-php', 'tree-sitter-ruby', 'tree-sitter-bash')
WEB = {'.js', '.jsx', '.ts', '.tsx', '.cjs', '.mjs', '.vue', '.svelte'}
DOTNET = {'.cs', '.razor', '.cshtml'}
EMBEDDED = {'.vue', '.svelte', '.razor', '.cshtml'}
DECLS = {
    'method_elem': 'method_signature', 'function_signature': 'function_signature', 'class': 'class', 'module': 'module', 'method': 'method', 'singleton_method': 'method',
    'trait_item': 'trait', 'struct_item': 'struct', 'enum_item': 'enum',
    'function_item': 'function', 'function_signature_item': 'function_signature',
    'function_definition': 'function', 'object_declaration': 'object', 'trait_declaration': 'trait',
    'protocol_declaration': 'protocol', 'init_declaration': 'constructor',
    'enum_declaration': 'enum', 'record_declaration': 'record', 'annotation_type_declaration': 'interface',
}
TYPES = {'class', 'struct', 'interface', 'trait', 'protocol', 'object', 'enum', 'record',
         'class_declaration', 'struct_declaration', 'interface_declaration', 'record_declaration', 'component'}
CALLS = {'method_invocation': 'name', 'function_call_expression': 'function',
         'member_call_expression': 'name', 'scoped_call_expression': 'name',
         'call': 'method', 'command': 'name', 'explicit_constructor_invocation': 'constructor'}
BASES = {'superclass', 'super_interfaces', 'extends_interfaces', 'delegation_specifier',
         'base_clause', 'class_interface_clause', 'inheritance_specifier', 'extends_clause',
         'implements_clause', 'base_list', 'class_heritage'}


def family(file):
    ext = Path(file).suffix.lower()
    if ext in WEB:
        return 'web'
    if ext in DOTNET:
        return 'dotnet'
    return GRAMMARS.get(ext, ext)


def sql(extractor, file, corpus, text, key):
    # Ignore quoted values and comments while retaining source offsets.
    clean = re.sub(r"(?s)/\*.*?\*/|--[^\n]*|'(?:''|[^'])*'",
                   lambda m: re.sub(r'[^\n]', ' ', m[0]), text)
    pattern = r'\bCREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?(TABLE|VIEW|FUNCTION|PROCEDURE)\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w."\x60\[\]]+)'
    matches = list(re.finditer(pattern, clean, re.I))
    for i, match in enumerate(matches):
        start = match.start()
        stop = matches[i + 1].start() if i + 1 < len(matches) else len(clean)
        body = clean[match.end():stop]
        batch = re.search(r'(?im)^\s*GO\s*$', body)
        if batch:
            body = body[:batch.start()]
        line = clean.count('\n', 0, start) + 1
        end = clean.count('\n', 0, match.end() + len(body.rstrip())) + 1
        name = re.sub(r'["\x60\[\]]', '', match[2])
        child = extractor.node(file, corpus, name.split('.')[-1], match[1].lower(), line, end,
                               name, column=start - clean.rfind('\n', 0, start) - 1, metadata={'evidence': 'regex'})
        extractor.edge(key, child, 'contains', file, line, resolution='regex_hint')
        for ref in re.finditer(r'\b(EXEC(?:UTE)?|CALL|FROM|JOIN|UPDATE|INTO|REFERENCES)\s+([\w.\[\]]+)', body, re.I):
            offset = match.end() + ref.start()
            relation = 'calls' if ref[1].upper() in {'CALL', 'EXEC', 'EXECUTE'} else 'references'
            extractor.reference(child, re.sub(r'[\[\]]', '', ref[2]), relation, file,
                                clean.count('\n', 0, offset) + 1, offset - clean.rfind('\n', 0, offset) - 1)


def embedded(extractor, file, corpus, text, key, web):
    label = Path(file).stem
    component = extractor.node(file, corpus, label, 'component', end_line=max(1, len(text.splitlines())))
    extractor.edge(key, component, 'contains', file, 1)
    for match in re.finditer(r'<([A-Z][\w.]*)\b|@(?:inject|inherits)\s+([\w.<>]+)', text):
        extractor.reference(component, match[1] or match[2], 'renders' if match[1] else 'references',
                            file, text.count('\n', 0, match.start()) + 1)
    if web:
        for match in re.finditer(r'<script\b([^>]*)>(.*?)</script\s*>', text, re.I | re.S):
            lang = 'typescript' if re.search(r'\blang\s*=\s*["\x27]ts["\x27]', match[1], re.I) else 'javascript'
            extractor.syntax(file, corpus, match[2].encode(), component, lang,
                             text.count('\n', 0, match.start(2)), label)
    else:
        # Let the C# grammar find the matching brace even with nested blocks or strings.
        for match in re.finditer(r'@(?:code|functions)\s*\{', text):
            wrapped = b'class RazorBlock {' + text[match.end():].encode()
            root = extractor.parser('c_sharp').parse(wrapped).root_node
            block = next((n for n in root.named_children if n.type == 'class_declaration'), None)
            if not block:
                extractor.diagnostics.append({'file': file, 'error': 'Invalid Razor C# block'})
                continue
            extractor.syntax(file, corpus, wrapped[:block.end_byte], component, 'c_sharp',
                             text.count('\n', 0, match.end()), label)
