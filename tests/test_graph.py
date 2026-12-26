from contextlib import closing
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from code_graph import cache, storage
from code_graph.extract import Extractor
from code_graph.project import Repository
from code_graph.service import Service, byte_size

PARSERS = all(importlib.util.find_spec(p) for p in ('tree_sitter', 'tree_sitter_c_sharp', 'tree_sitter_javascript', 'tree_sitter_typescript'))


class RepositoryCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = Service(self.root)
        self.repo = self.service.repository

    def write(self, file, content):
        path = self.root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return path

    def seed(self):
        self.write('app.py', 'def save_record(value):\n    """Persist a record."""\n    return value\n\ndef handle_request(value):\n    return save_record(value)\n')
        self.write('docs/guide.md', '# Storage design\nRecords persist in the database.\n\n## Recovery\nRestore backups.\n')
        self.service.build()

    def test_python_build_search_context_and_path(self):
        self.seed()
        self.assertEqual(self.service.status()['state'], 'FRESH')
        result = self.service.search('save_record')
        self.assertEqual(result['nodes'][0]['label'], 'save_record')
        context = self.service.context('handle_request', relations=['calls'])
        self.assertTrue(any(n['label'] == 'save_record' for n in context['nodes']))
        self.assertTrue(any('return save_record(value)' in s['text'] for s in context['snippets']))
        path = self.service.path('handle_request', 'save_record', directed=True)
        self.assertEqual(path['hops'], 1)
        self.assertEqual(path['edges'][0]['resolution'], 'unique_syntax_candidate')

    def test_natural_language_and_camel_case_search(self):
        self.write('app.py', 'def ProcessPayment():\n    """Handle billing invoices."""\n    pass\n')
        self.service.build()
        self.assertEqual(self.service.search('payment')['nodes'][0]['label'], 'ProcessPayment')
        self.assertEqual(self.service.search('billing invoice')['nodes'][0]['label'], 'ProcessPayment')

    def test_doc_body_and_heading_are_searchable(self):
        self.seed()
        result = self.service.search('backups', corpus='documentation')
        self.assertEqual(result['nodes'][0]['label'], 'Recovery')

    def test_source_membership_and_contents_invalidate(self):
        self.seed()
        for action in ('change', 'add', 'delete'):
            with self.subTest(action=action):
                self.service.build()
                if action == 'change':
                    self.write('app.py', 'def changed(): pass\n')
                elif action == 'add':
                    self.write('new.py', 'def added(): pass\n')
                else:
                    (self.root / 'new.py').unlink()
                self.assertEqual(self.service.status()['state'], 'STALE')
                with self.assertRaisesRegex(ValueError, 'STALE'):
                    self.service.search('changed')

    def test_configuration_invalidates_cache(self):
        self.seed()
        self.write('code-graph.json', json.dumps({'include': ['docs']}))
        self.assertTrue(self.service.status()['engine_changed'])
        self.service.build()
        self.assertTrue(all(n.get('file') != 'app.py' for n in self.service.search('save_record')['nodes']))

    def test_parse_failure_preserves_previous_generation(self):
        self.seed()
        pointer = (self.repo.cache_root() / 'current.json').read_bytes()
        self.write('app.py', 'def broken(\n')
        with self.assertRaisesRegex(ValueError, 'Extraction failed'):
            self.service.build()
        self.assertEqual((self.repo.cache_root() / 'current.json').read_bytes(), pointer)
        self.assertEqual(len(cache.generations(self.repo.cache_root())), 1)

    def test_edit_during_build_refuses_publication(self):
        self.seed()
        pointer = (self.repo.cache_root() / 'current.json').read_bytes()
        create = storage.create
        def mutate(*args):
            create(*args)
            self.write('app.py', 'def edited(): pass\n')
        with patch('code_graph.project.storage.create', side_effect=mutate):
            with self.assertRaisesRegex(ValueError, 'changed during build'):
                self.service.build(full=True)
        self.assertEqual((self.repo.cache_root() / 'current.json').read_bytes(), pointer)

    def test_old_reader_survives_publication(self):
        self.seed()
        with self.repo.graph() as (old_graph, generation):
            self.write('app.py', 'def replacement(): pass\n')
            self.service.build()
            self.assertTrue(old_graph.search('save_record'))
            self.assertTrue(generation.is_dir())
        self.assertEqual(len(cache.generations(self.repo.cache_root())), 2)

    def test_concurrent_build_lock(self):
        self.seed()
        with cache.lock(self.repo.cache_root() / 'build.lock', exclusive=True):
            with self.assertRaisesRegex(ValueError, 'Another build'):
                self.service.build()

    def test_symlinks_and_vendor_are_excluded(self):
        self.write('app.py', 'def public(): pass\n')
        self.write('node_modules/x.py', 'def hidden(): pass\n')
        self.write('real/nested.py', 'def nested(): pass\n')
        (self.root / 'alias').symlink_to(self.root / 'real', target_is_directory=True)
        (self.root / 'link.py').symlink_to(self.root / 'app.py')
        paths, _ = self.repo.source_paths()
        self.assertEqual(paths, ['app.py', 'real/nested.py'])
        with self.assertRaises(ValueError):
            self.repo.safe_path('alias/nested.py')
        with self.assertRaises(ValueError):
            self.repo.safe_path('../outside')

    def test_unsafe_cache_roots_are_rejected(self):
        for value in ('.', '../outside', '/tmp/outside'):
            self.write('code-graph.json', json.dumps({'cache_directory': value}))
            with self.assertRaises(ValueError):
                self.repo.cache_root()

    def test_gitignore_and_untracked_sources(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        self.write('.gitignore', 'ignored.py\n')
        self.write('ignored.py', 'def hidden(): pass\n')
        self.write('app.py', 'def visible(): pass\n')
        paths, discovery = self.repo.source_paths()
        self.assertEqual(discovery, 'git')
        self.assertEqual(paths, ['app.py'])

    def test_no_git_binary_falls_back_to_directory_walk(self):
        self.write('app.py', 'def visible(): pass\n')
        with patch('code_graph.project.subprocess.run', side_effect=FileNotFoundError):
            paths, discovery = self.repo.source_paths()
        self.assertEqual(paths, ['app.py'])
        self.assertEqual(discovery, 'walk')

    def test_git_discovery_does_not_execute_project_fsmonitor(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        hook = self.write('monitor.sh', '#!/bin/sh\ntouch "' + str(self.root / 'executed') + '"\n')
        hook.chmod(0o755)
        subprocess.run(['git', '-C', str(self.root), 'config', 'core.fsmonitor', str(hook)], check=True)
        self.repo.source_paths()
        self.assertFalse((self.root / 'executed').exists())

    def test_oversize_and_unsupported_coverage_is_explicit(self):
        self.write('large.py', '#' * 300)
        self.write('settings.json', '{}')
        self.write('code-graph.json', json.dumps({'max_file_bytes': 100}))
        result = self.service.build()['coverage']
        self.assertEqual(result['skipped_count'], 1)
        self.assertEqual(result['file_level_sample'], ['settings.json'])

    def test_unicode_context_byte_budget_and_no_dangling_edges(self):
        self.write('app.py', 'def greeting():\n    """' + 'Xin chào thế giới 😀 ' * 150 + '"""\n    return "chào"\n\ndef caller():\n    return greeting()\n')
        self.service.build()
        for budget in (1024, 2048, 4096, 16000):
            with self.subTest(budget=budget):
                result = self.service.context('greeting', max_bytes=budget)
                self.assertLessEqual(byte_size(result), budget)
                self.assertEqual(result['budget']['bytes'], byte_size(result))
                ids = {n['id'] for n in result['nodes']}
                self.assertTrue(set(result['seeds']) <= ids)
                self.assertTrue(all(e['source'] in ids and e['target'] in ids for e in result['edges']))

    def test_budget_preserves_seed_source_when_it_fits(self):
        self.write('app.py', 'def needle():\n    return 42\n\n' + '\n'.join(f'def caller_{i}():\n    return needle()\n' for i in range(40)))
        self.service.build()
        result = self.service.context('needle', max_bytes=3000)
        self.assertTrue(any('def needle' in s['text'] for s in result['snippets']))
        self.assertTrue(result['truncated'])

    def test_read_is_bounded_and_reports_actual_end_line(self):
        self.write('app.py', '# ' + 'x' * 3000 + '\n' + '\n'.join(f'# line {i}' for i in range(30)))
        self.service.build()
        result = self.service.read('app.py', max_bytes=1024)
        self.assertLessEqual(byte_size(result), 1024)
        self.assertTrue(result['truncated'])
        for snippet in result['snippets']:
            self.assertEqual(snippet['end_line'], snippet['line'] + len(snippet['text'].splitlines()) - 1)
        with self.assertRaises(ValueError):
            self.service.read('../secret')

    def test_exact_id_disambiguates_duplicate_names(self):
        self.write('a.py', 'def duplicate(): pass\n')
        self.write('b.py', 'def duplicate(): pass\n')
        self.service.build()
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            self.service.path('duplicate', 'duplicate')
        ids = [n['id'] for n in self.service.search('duplicate')['nodes']]
        self.assertEqual(self.service.context(ids[0])['seeds'], [ids[0]])
        self.assertEqual(self.service.path(ids[0], ids[0])['hops'], 0)

    def test_path_and_corpus_filters_apply_to_neighbors(self):
        self.write('backend/a.py', 'def target(): pass\n')
        self.write('frontend/b.py', 'def call(): return target()\n')
        self.service.build()
        result = self.service.context('target', corpus='backend', path_prefix='backend')
        self.assertTrue(all(n.get('file', 'backend').startswith('backend') for n in result['nodes']))

    def test_incoming_outgoing_and_relation_filters(self):
        self.seed()
        outgoing = self.service.context('save_record', direction='outgoing', relations=['calls'])
        incoming = self.service.context('save_record', direction='incoming', relations=['calls'])
        self.assertEqual(len(outgoing['nodes']), 1)
        self.assertTrue(any(n['label'] == 'handle_request' for n in incoming['nodes']))

    def test_parameters_reject_bool_and_negative_depth(self):
        self.seed()
        for options in ({'limit': True}, {'depth': -1}, {'max_bytes': 10}, {'corpus': 'unknown'}, {'budget_tokens': 2}):
            with self.assertRaises(ValueError):
                self.service.context('save', **options)

    @unittest.skipUnless(PARSERS, 'install the parsers extra')
    def test_multi_language_declarations_and_calls(self):
        self.write('model.cs', 'class Entity {} class AppDb : DbContext { public DbSet<Entity> Entities {get;set;} void Save(){} void Run(){ Save(); } }')
        self.write('web/panel.tsx', 'interface Props { title: string }\nconst Panel = (p: Props) => <h1>{p.title}</h1>; export default Panel;')
        self.write('web/service.ts', 'export function send(value: string): string { return value; }\nexport function run(): string { return send("x"); }')
        self.write('frontend/app.js', 'function work() {}\nconst run = () => work();')
        self.service.build()
        for symbol in ('Entity', 'Panel', 'send', 'work', 'Entities'):
            self.assertTrue(self.service.search(symbol)['nodes'], symbol)
        self.assertEqual(self.service.path('Run', 'Save', directed=True)['hops'], 1)
        self.assertTrue(self.service.context('Entities', relations=['models'])['edges'])
        panel = self.service.search('Panel')['nodes'][0]
        self.assertEqual(panel['file'], 'web/panel.tsx')

    @unittest.skipUnless(PARSERS, 'install the parsers extra')
    def test_csharp_namespaces_and_same_line_overloads_are_distinct(self):
        self.write('types.cs', 'namespace A { class C { void Run() {} void Run(int x) {} } } namespace B { class C {} }')
        self.service.build()
        classes = self.service.search('C', kind='class_declaration')['nodes']
        self.assertEqual({n['qualified'] for n in classes}, {'A.C', 'B.C'})
        methods = self.service.search('Run', kind='method_declaration')['nodes']
        self.assertEqual(len({n['id'] for n in methods}), 2)

    def test_ambiguous_resolution_keeps_all_candidates(self):
        extractor = Extractor()
        for name in ('a.py', 'b.py'):
            extractor.file(name, 'backend', b'def target(): pass\n')
        extractor.file('c.py', 'backend', b'def call(): target()\n')
        nodes, edges = extractor.finish()
        edge = next(e for e in edges if e['relation'] == 'calls')
        self.assertEqual(edge['resolution'], 'ambiguous')
        self.assertEqual(len(edge['candidates']), 2)
        self.assertEqual(next(n for n in nodes if n['id'] == edge['target'])['kind'], 'external')

    def test_exact_external_id_is_navigable(self):
        self.write('app.py', 'def call(): return unknown()\n')
        self.service.build()
        context = self.service.context('call')
        external = next(n for n in context['nodes'] if n['kind'] == 'external')
        self.assertTrue(self.service.context(external['id'])['nodes'])
        self.assertEqual(self.service.path('call', external['id'], directed=True)['hops'], 1)

    def test_repeated_calls_on_distinct_lines_preserve_evidence(self):
        extractor = Extractor()
        extractor.file('app.py', 'backend', b'def target(): pass\ndef call():\n    target()\n    target()\n')
        _, edges = extractor.finish()
        self.assertEqual([e['line'] for e in edges if e['relation'] == 'calls'], [3, 4])

    def test_same_line_calls_are_separate_and_literals_are_not_symbols(self):
        extractor = Extractor()
        extractor.file('app.py', 'backend', b'def target(): pass\ndef call(): target(); target(); query("PRIVATE_LITERAL").fetch()\n')
        nodes, edges = extractor.finish()
        calls = [e for e in edges if e['relation'] == 'calls' and e['target'] == next(n['id'] for n in nodes if n['label'] == 'target')]
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0]['column'], calls[1]['column'])
        self.assertFalse(any('PRIVATE_LITERAL' in n['label'] for n in nodes))

    def test_context_snippets_never_repeat_source_lines(self):
        self.seed()
        result = self.service.context('handle_request')
        seen = set()
        for snippet in result['snippets']:
            lines = {(snippet['file'], n) for n in range(snippet['line'], snippet['end_line'] + 1)}
            self.assertFalse(seen & lines)
            seen.update(lines)


if __name__ == '__main__':
    unittest.main()
