"""Small document index; source contents remain in the user's repository."""
from html.parser import HTMLParser
from pathlib import Path
import re
from .extract import identifier


class Text(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts = []; self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style'}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {'script', 'style'}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def document(extractor, file, text):
    lines = text.splitlines()
    parent = extractor.node(file, 'documentation', Path(file).name, 'document', end_line=max(1, len(lines)))
    sections = [(i + 1, m[1]) for i, line in enumerate(lines) if (m := re.match(r'^#{1,6}\s+(.+?)\s*#*$', line))]
    if not sections or sections[0][0] > 1:
        sections.insert(0, (1, Path(file).stem))
    for index, (line, title) in enumerate(sections):
        end = sections[index + 1][0] - 1 if index + 1 < len(sections) else max(1, len(lines))
        body = '\n'.join(lines[line - 1:end])
        if Path(file).suffix in {'.html', '.htm'}:
            parser = Text(); parser.feed(body); body = ' '.join(parser.parts)
        words = ' '.join(dict.fromkeys(re.findall(r'[^\W_]+', body)))[:6000]
        child = extractor.node(file, 'documentation', title[:240], 'section', line, end,
                               summary=re.sub(r'\s+', ' ', body)[:320], vocabulary=words)
        extractor.edge(parent, child, 'contains', file, line)


def enrich_models(nodes, edges, sources):
    """Optional EF Core hints. Regex evidence is marked separately from parser evidence."""
    by_name = {}
    for node in nodes:
        if node.get('file'):
            by_name.setdefault(node['label'], []).append(node)
    for file, text in sources:
        if not re.search(r'\bclass\s+\w+[^\{]*:\s*[^\{]*\bDbContext\b', text):
            continue
        file_node = next(n for n in nodes if n.get('file') == file and n['kind'] == 'file')
        for match in re.finditer(r'\bDbSet\s*<\s*([\w.]+)\s*>\s+(\w+)', text):
            line = text.count('\n', 0, match.start()) + 1
            key = identifier(file, 'dbset', match[2], line)
            nodes.append({'id': key, 'file': file, 'corpus': 'backend', 'label': match[2], 'kind': 'dbset',
                          'line': line, 'end_line': line, 'metadata': {'entity': match[1], 'evidence': 'regex'}})
            edges.append({'source': file_node['id'], 'target': key, 'relation': 'contains', 'file': file, 'line': line, 'resolution': 'regex_hint'})
            candidates = [n for n in by_name.get(match[1].split('.')[-1], []) if n['kind'] in {'class_declaration', 'record_declaration'}]
            if len(candidates) == 1:
                edges.append({'source': key, 'target': candidates[0]['id'], 'relation': 'models', 'file': file, 'line': line, 'resolution': 'regex_hint'})
