import importlib.util
from pathlib import Path
import tempfile
import unittest

from code_graph.service import Service, byte_size
from code_graph.languages import GRAMMARS


class FlowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service = Service(self.root)

    def put(self, file, text):
        (self.root / file).write_text(text, encoding='utf-8')

    def test_cross_file_reverse_recursive_and_ambiguous(self):
        self.put('api.py', 'def main(): dispatch()\n')
        self.put('service.py', 'def dispatch(): persist(); notify()\n')
        self.put('store.py', 'def persist(): persist()\ndef notify(): pass\n')
        self.put('other.py', 'def notify(): persist()\n')
        self.service.build()
        graph = self.service.flow('main', depth=12)
        self.assertEqual([n['label'] for n in graph['nodes']], ['main', 'dispatch', 'persist', 'notify'])
        self.assertEqual(graph['nodes'][-1]['kind'], 'external')
        self.assertEqual(len(graph['edges']), 4)
        self.assertEqual(graph['edges'][2]['resolution'], 'ambiguous')
        self.assertIn('main', [n['label'] for n in self.service.flow('persist', direction='incoming')['nodes']])
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            self.service.flow('notify')
        small = self.service.flow('main', max_bytes=1024)
        self.assertLessEqual(byte_size(small), 1024)
        self.assertTrue(small['truncated'])
        self.assertEqual(small['nodes'][0]['label'], 'main')

    def test_compact_preserves_ambiguous_candidates_and_unicode(self):
        self.put('app.py', 'def gọi(): save()')
        self.put('a.py', 'def save(): pass')
        self.put('b.py', 'def save(): pass')
        self.service.build()
        plain = self.service.flow('gọi')
        compact = self.service.flow('gọi', compact=True)
        self.assertEqual(compact['budget']['bytes'], byte_size(compact))
        self.assertEqual(compact['candidates_by_edge_index']['0'], plain['edges'][0]['candidates'])
        self.assertEqual(compact['nodes'][0][0], 'gọi')
        self.assertEqual(compact['edges'][0][-1], 'ambiguous')

    def test_compact_budget_retains_entry_and_connected_prefix(self):
        self.put('api.py', 'def entry(): ' + 'entry(); ' * 25 + 'save()\ndef save(): done()\ndef done(): pass')
        self.service.build()
        result = self.service.flow('entry', compact=True, max_bytes=1024)
        self.assertLessEqual(byte_size(result), 1024)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['nodes'][0][0], 'entry')
        seen = {0}
        for a, b, *_ in result['edges']:
            self.assertIn(a, seen)
            seen.add(b)
        self.assertEqual(seen, set(range(len(result['nodes']))))

    def test_scoped_methods(self):
        self.put('api.py', 'class A:\n def start(self): self.save()\n def save(self): pass\nclass B:\n def save(self): pass\n')
        self.service.build()
        self.assertEqual(self.service.flow('A.start')['nodes'][1]['qualified'], 'A.save')

    def test_python_receiver(self):
        self.put('app.py', 'class A:\n def save(self): pass\nclass B:\n def save(self): pass\ndef entry(repo: B): repo.save()')
        self.service.build()
        self.assertEqual(self.service.flow('entry')['nodes'][1]['qualified'], 'B.save')

    @unittest.skipUnless(importlib.util.find_spec('tree_sitter_c_sharp') and
                         importlib.util.find_spec('tree_sitter_typescript'), 'install .[parsers]')
    def test_typed_member_across_files(self):
        self.put('Api.cs', 'class Api { private readonly Store _db; void Run(){_db.Save();} }')
        self.put('Store.cs', 'class Store { public void Save(){} } class Other { public void Save(){} }')
        self.put('Api.ts', 'class Api { private db: Store; run(){this.db.save();} }')
        self.put('Store.ts', 'class Store { save(){} } class Other { save(){} }')
        self.service.build()
        for start, target in [('Api.Run', 'Store.Save'), ('Api.run', 'Store.save')]:
            self.assertEqual(self.service.flow(start)['nodes'][1]['qualified'], target)

    def test_sql(self):
        self.put('data.sql', 'CREATE PROCEDURE Dispatch AS\n EXEC SaveItem;\nGO\nCREATE PROCEDURE SaveItem AS\n SELECT * FROM Items;\nGO\nCREATE TABLE Items(id int);')
        self.service.build()
        self.assertEqual(self.service.flow('Dispatch')['nodes'][1]['label'], 'SaveItem')
        self.assertEqual(self.service.context('SaveItem', relations=['references'])['nodes'][1]['label'], 'Items')

    @unittest.skipUnless(all(importlib.util.find_spec('tree_sitter_' + g) for g in set(GRAMMARS.values())),
                         'install .[parsers]')
    def test_languages(self):
        samples = {
            'go': 'package p\ntype Worker struct{}\nfunc (w *Worker) start(){w.save()}\nfunc (w *Worker) save(){}\n',
            'rs': 'struct Worker {} impl Worker {fn start(&self){self.save();} fn save(&self){} }',
            'java': 'class Worker { void start(){this.save();} void save(){} }',
            'kt': 'class Worker {\n fun start(){this.save()}\n fun save(){}\n}',
            'swift': 'class Worker {\n func start(){ self.save() }\n func save(){}\n}',
            'php': '<?php class Worker {function start(){ $this->save(); } function save(){} }',
            'rb': 'class Worker\n def start\n self.save()\n end\n def save\n end\nend',
            'sh': 'start() { save; }\nsave() { echo done; }\n',
            'cs': 'class Worker { void start(){this.save();} void save(){} }',
            'ts': 'class Worker { start(){this.save();} save(){} }',
            'js': 'class Runner { begin(){this.end();} end(){} }',
            'vue': '<script lang="ts">\nfunction beginVue(){finishVue()}\nfunction finishVue(){}\n</script>',
            'svelte': '<script>function beginUI(){finishUI()} function finishUI(){}</script>',
            'razor': '<h1>Demo</h1>\n@code { void beginUI(){ finishUI(); } void finishUI(){} }',
        }
        for ext, code in samples.items():
            self.put('Demo.' + ext, code)
        self.service.build()
        for ext in samples:
            with self.subTest(language=ext):
                start, end = {'js': ('begin', 'end'), 'vue': ('beginVue', 'finishVue'),
                              'svelte': ('beginUI', 'finishUI'), 'razor': ('beginUI', 'finishUI')}.get(ext, ('start', 'save'))
                file = 'Demo.' + ext
                node = self.service.search(start, path_prefix=file)['nodes'][0]
                flow = self.service.flow(node['id'])
                self.assertEqual((flow['nodes'][1]['label'], flow['nodes'][1].get('file')), (end, file))
                if ext != 'sh':
                    container = self.service.search(node['qualified'].split('.')[0], path_prefix=file)['nodes'][0]
                    self.assertIn(node['id'], [n['id'] for n in self.service.flow(container['id'])['nodes']])
