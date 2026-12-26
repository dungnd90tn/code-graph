from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from code_graph import cache, cli
from code_graph.extract import Extractor
from code_graph.service import Service


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = Service(self.root)
        self.repo = self.service.repository
        self.cache = self.repo.cache_root()

    def write(self, file, text):
        path = self.root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def initial(self):
        self.write('target.py', 'def target(): return 1\n')
        self.write('caller.py', 'def caller(): return target()\n')
        return self.service.build()

    def test_unchanged_build_reuses_generation_without_parsing(self):
        first = self.initial()
        with patch.object(Extractor, 'file', side_effect=AssertionError('unexpected parse')):
            second = self.service.build()
        self.assertTrue(second['unchanged'])
        self.assertEqual(second['generation'], first['generation'])
        self.assertEqual(second['parsed_files'], 0)
        self.assertEqual(second['reused_files'], 2)
        self.assertEqual(len(cache.generations(self.cache)), 1)

    def test_only_modified_file_is_parsed_and_global_resolution_changes(self):
        self.initial()
        self.write('target.py', 'def replacement(): return 2\n')
        original = Extractor.file
        parsed = []
        def record(extractor, file, *args):
            parsed.append(file)
            return original(extractor, file, *args)
        with patch.object(Extractor, 'file', new=record):
            result = self.service.build()
        self.assertEqual(parsed, ['target.py'])
        self.assertEqual((result['parsed_files'], result['reused_files']), (1, 1))
        edges = self.service.context('caller')['edges']
        self.assertTrue(any(e['resolution'] == 'external_or_unresolved' for e in edges))
        self.assertFalse(any(e['resolution'] == 'unique_syntax_candidate' for e in edges))

    def test_added_and_deleted_declarations_resolve_unchanged_callers(self):
        self.write('caller.py', 'def caller(): return later()\n')
        self.service.build()
        self.write('later.py', 'def later(): return 1\n')
        result = self.service.build()
        self.assertEqual(result['reused_files'], 1)
        self.assertEqual(self.service.path('caller', 'later', directed=True)['hops'], 1)
        (self.root / 'later.py').unlink()
        result = self.service.build()
        self.assertEqual(result['removed_files'], 1)
        self.assertEqual(result['parsed_files'], 0)
        self.assertTrue(any(e['resolution'] == 'external_or_unresolved' for e in self.service.context('caller')['edges']))

    def test_duplicate_added_target_turns_existing_edge_ambiguous(self):
        self.initial()
        self.write('other.py', 'def target(): return 3\n')
        result = self.service.build()
        self.assertEqual(result['reused_files'], 2)
        edge = next(e for e in self.service.context('caller')['edges'] if e['relation'] == 'calls')
        self.assertEqual(edge['resolution'], 'ambiguous')
        self.assertEqual(len(edge['candidates']), 2)

    def test_full_and_incremental_graphs_have_identical_nodes_and_edges(self):
        self.initial()
        self.write('target.py', 'def target(): return 5\n')
        self.service.build()
        def snapshot():
            with self.repo.graph() as (graph, _):
                return (list(map(tuple, graph.db.execute('SELECT * FROM nodes ORDER BY id'))),
                        list(map(tuple, graph.db.execute('SELECT source,target,relation,file_id,line,column_number,resolution,candidates FROM edges ORDER BY id'))))
        incremental = snapshot()
        full = self.service.build(full=True)
        self.assertEqual(full['reused_files'], 0)
        self.assertEqual(full['parsed_files'], 2)
        self.assertEqual(snapshot(), incremental)

    def test_extractor_change_disables_fragment_reuse(self):
        self.initial()
        with patch.object(self.repo, 'extraction_digest', return_value='new-extractor'):
            result = self.service.build()
        self.assertEqual(result['reused_files'], 0)
        self.assertEqual(result['parsed_files'], 2)

    def test_scope_corpus_change_reextracts_affected_file(self):
        self.initial()
        self.write('code-graph.json', json.dumps({'frontend': ['caller.py']}))
        result = self.service.build()
        self.assertEqual(result['parsed_files'], 1)
        self.assertEqual(result['reused_files'], 1)
        self.assertTrue(self.service.search('caller', corpus='frontend')['nodes'])

    def test_version_one_cache_migrates_via_full_extraction(self):
        self.initial()
        generation = cache.current(self.cache)
        with closing(sqlite3.connect(generation / 'graph.sqlite')) as db:
            db.execute('PRAGMA user_version=1')
            db.execute('DROP TABLE extraction_cache')
        result = self.service.build()
        self.assertEqual(result['parsed_files'], 2)
        self.assertEqual(result['reused_files'], 0)
        self.assertEqual(self.service.status()['state'], 'FRESH')

    def test_auto_retention_keeps_current_and_latest_backup(self):
        self.initial()
        for value in (2, 3, 4):
            self.write('target.py', f'def target(): return {value}\n')
            result = self.service.build()
        self.assertEqual(len(cache.generations(self.cache)), 2)
        self.assertEqual(len(result['retention']['deleted']), 1)

    def test_prune_is_dry_run_and_pins_are_respected(self):
        cache.configure(self.cache, auto_prune=False)
        first = self.initial()['generation']
        cache.set_pin(self.cache, first, reason='review evidence')
        self.write('target.py', 'def target(): return 2\n')
        second = self.service.build()['generation']
        self.write('target.py', 'def target(): return 3\n')
        third = self.service.build()['generation']
        preview = cache.prune(self.cache, keep=1)
        self.assertTrue(preview['dry_run'])
        self.assertEqual(preview['eligible'], [second])
        self.assertTrue((self.cache / second).exists())
        result = cache.prune(self.cache, keep=1, apply=True)
        self.assertEqual(result['deleted'], [second])
        self.assertTrue((self.cache / first).exists())
        self.assertEqual(cache.current(self.cache).name, third)
        cache.set_pin(self.cache, first, enabled=False)
        self.assertEqual(cache.prune(self.cache, keep=1, apply=True)['deleted'], [first])

    def test_active_reader_is_skipped_then_becomes_eligible(self):
        cache.configure(self.cache, auto_prune=False)
        first = self.initial()['generation']
        with self.repo.graph() as (graph, _):
            self.write('target.py', 'def target(): return 2\n')
            self.service.build()
            result = cache.prune(self.cache, keep=1, apply=True)
            row = next(r for r in result['generations'] if r['generation'] == first)
            self.assertIn('active_reader', row['protected'])
            self.assertFalse(result['deleted'])
            self.assertTrue(graph.search('target'))
        self.assertEqual(cache.prune(self.cache, keep=1, apply=True)['deleted'], [first])

    def test_unknown_files_and_legacy_generations_are_protected(self):
        cache.configure(self.cache, auto_prune=False)
        first = self.initial()['generation']
        (self.cache / first / 'notes.txt').write_text('keep this')
        self.write('target.py', 'def target(): return 2\n')
        second = self.service.build()['generation']
        (self.cache / second / 'generation.json').unlink()
        self.write('target.py', 'def target(): return 3\n')
        self.service.build()
        result = cache.prune(self.cache, keep=1, apply=True)
        self.assertFalse(result['deleted'])
        self.assertTrue((self.cache / first / 'notes.txt').exists())
        self.assertTrue((self.cache / second).exists())

    def test_minimum_age_and_unsafe_generations_are_protected(self):
        cache.configure(self.cache, auto_prune=False, min_age_seconds=3600)
        first = self.initial()['generation']
        self.write('target.py', 'def target(): return 2\n')
        self.service.build()
        link = self.cache / ('gen-' + 'a' * 32)
        link.symlink_to(self.root, target_is_directory=True)
        result = cache.prune(self.cache, keep=1, apply=True)
        self.assertFalse(result['deleted'])
        reasons = {r['generation']: r['protected'] for r in result['generations']}
        self.assertIn('minimum_age', reasons[first])
        self.assertIn('unsafe_path', reasons[link.name])

    def test_cleanup_refuses_unhealthy_retained_database(self):
        cache.configure(self.cache, auto_prune=False)
        first = self.initial()['generation']
        self.write('target.py', 'def target(): return 2\n')
        second = self.service.build()['generation']
        (self.cache / second / 'graph.sqlite').write_bytes(b'corrupt')
        with self.assertRaises(sqlite3.Error):
            cache.prune(self.cache, keep=1, apply=True)
        self.assertTrue((self.cache / first).exists())

    def test_prune_and_build_are_serialized(self):
        self.initial()
        with cache.lock(self.cache / 'build.lock', exclusive=True):
            with self.assertRaisesRegex(ValueError, 'active'):
                cache.prune(self.cache, apply=True)

    def test_retention_config_does_not_invalidate_graph(self):
        self.initial()
        cache.configure(self.cache, keep=4, auto_prune=False)
        self.assertEqual(self.service.status()['state'], 'FRESH')
        for changes in ({'keep': 0}, {'min_age_seconds': -1}, {'auto_prune': 'yes'}):
            with self.assertRaises(ValueError):
                cache.configure(self.cache, **changes)

    def test_watch_builds_changed_files_and_recovers_after_syntax_error(self):
        self.write('target.py', 'def target(): return 1\n')
        watcher = self.repo.watch(interval=.05, debounce=0, max_cycles=4)
        self.assertEqual(next(watcher)['event'], 'built')
        self.write('target.py', 'def broken(\n')
        self.assertEqual(next(watcher)['event'], 'build_error')
        self.write('target.py', 'def target(): return 2\n')
        event = next(watcher)
        self.assertEqual(event['event'], 'built')
        self.assertEqual(event['parsed_files'], 1)
        watcher.close()
        self.assertEqual(self.service.status()['state'], 'FRESH')

    def test_watch_debounces_rapid_changes(self):
        self.initial()
        # Monotonic calls: initialize, first scan, initial snapshot, next snapshot,
        # debounce comparison, next scan; source changes between consecutive polls.
        calls = 0
        def edits(_):
            nonlocal calls
            calls += 1
            if calls <= 2:
                self.write('target.py', f'def target(): return {calls + 1}\n')
        with patch('code_graph.project.time.sleep', side_effect=edits), patch('code_graph.project.time.monotonic', side_effect=range(100)):
            events = list(self.repo.watch(interval=.05, debounce=1.5, max_cycles=4))
        self.assertEqual(len([e for e in events if e['event'] == 'built']), 1)
        self.assertEqual(self.service.status()['state'], 'FRESH')

    def test_watch_retries_after_transient_lock_without_another_edit(self):
        self.write('target.py', 'def target(): return 1\n')
        original = self.repo.build
        calls = 0
        def build():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError('Another build is active; retry after it finishes.')
            return original()
        with patch.object(self.repo, 'build', side_effect=build):
            events = list(self.repo.watch(interval=.05, debounce=0, max_cycles=2))
        self.assertEqual([event['event'] for event in events], ['build_error', 'built'])

    def test_watch_recovers_from_a_file_disappearing_during_scan(self):
        self.write('target.py', 'def target(): return 1\n')
        original = self.repo.source_paths
        calls = 0
        def paths():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise FileNotFoundError('save in progress')
            return original()
        with patch.object(self.repo, 'source_paths', side_effect=paths):
            events = list(self.repo.watch(interval=.05, debounce=0, max_cycles=2))
        self.assertEqual([event['event'] for event in events], ['scan_error', 'built'])

    def test_cli_full_watch_and_retention_commands(self):
        self.initial()
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(cli.main(['--root', str(self.root), 'build', '--full']), 0)
            self.assertEqual(json.loads(output.getvalue())['parsed_files'], 2)
        for args in (['watch', '--once'], ['cache'], ['cache', 'config', '--keep', '3'],
                     ['cache', 'pin', 'current'], ['cache', 'unpin', 'current'], ['cache', 'prune']):
            with self.subTest(args=args), patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(cli.main(['--root', str(self.root), *args]), 0)


if __name__ == '__main__':
    unittest.main()
