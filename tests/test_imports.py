"""Import evidence must survive fragment reuse and avoid unrelated namesakes."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

from code_graph.service import Service


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = Service(self.root)

    def put(self, file, code):
        path = self.root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code)

    def check_target(self, entry, file):
        graph = self.service.flow(entry)
        self.assertEqual(graph['nodes'][1].get('file'), file, graph)
        self.assertEqual(graph['edges'][0]['resolution'], 'import_candidate')

    def test_python_relative_alias_and_incremental_change(self):
        self.put('app/api.py', 'from .store import save as persist\ndef submit(): persist()')
        self.put('app/store.py', 'def save(): pass')
        self.put('legacy/store.py', 'def save(): pass')
        self.service.build()
        self.check_target('submit', 'app/store.py')
        (self.root / 'app/store.py').unlink()
        self.assertEqual(self.service.build()['parsed_files'], 0)
        self.assertEqual(self.service.flow('submit')['nodes'][1]['kind'], 'external')
        self.put('app/store.py', 'def save(): pass')
        self.assertEqual(self.service.build()['parsed_files'], 1)
        self.check_target('submit', 'app/store.py')

    def test_python_class_and_module_alias(self):
        self.put('src/lib/data.py', 'class Store:\n def save(self): pass')
        self.put('src/other.py', 'class Store:\n def save(self): pass')
        self.put('src/app.py', '''import lib.data as db
from lib.data import Store as Writer
def first(): db.Store().save()
def second(repo: Writer): repo.save()
''')
        self.service.build()
        for name in ('first', 'second'):
            self.check_target(name, 'src/lib/data.py')

    def test_python_dotted_import(self):
        self.put('pkg/store.py', 'def save(): pass')
        self.put('archive.py', 'def save(): pass')
        self.put('app.py', 'import pkg.store\ndef run(): pkg.store.save()')
        self.service.build()
        self.check_target('run', 'pkg/store.py')

    def test_missing_package_does_not_bind_unrelated_local(self):
        self.put('app.py', 'from not_installed import send\ndef entry(): send()')
        self.put('other.py', 'def send(): pass')
        self.service.build()
        self.assertEqual(self.service.flow('entry')['nodes'][1]['kind'], 'external')

    def test_ecmascript_named_namespace_default_and_handlers(self):
        if not importlib.util.find_spec('tree_sitter_typescript'):
            self.skipTest('install .[parsers]')
        self.put('lib/index.ts', 'export default class Db { static flush(){} } export function save(){}')
        self.put('other.ts', 'class Db {static flush(){}} function save(){}')
        self.put('api.ts', '''import Writer, {save as persist} from "./lib";
import * as data from "./lib/index.js";
function one(){persist();}
function two(){data.save();}
function three(){Writer.flush();}
app.get("/save", persist);
''')
        self.service.build()
        for name in ('one', 'two', 'three'):
            self.check_target(name, 'lib/index.ts')
        self.assertEqual(self.service.flow('GET /save')['nodes'][1]['file'], 'lib/index.ts')

    @unittest.skipUnless(importlib.util.find_spec('tree_sitter_javascript'), 'install .[parsers]')
    def test_reexports_cycles_and_private_symbols(self):
        self.put('entry.js', '''import {run, hidden} from './index';
function start(){ run(); }
function other(){ hidden(); }''')
        self.put('index.js', 'export {worker as run} from "./impl"; function hidden(){}')
        self.put('impl.js', 'export const worker = () => {};')
        self.service.build()
        self.check_target('start', 'impl.js')
        self.assertEqual(self.service.flow('other')['nodes'][1]['kind'], 'external')
        self.put('index.js', 'import {worker as internal} from "./impl"; export {internal as run};')
        self.service.build()
        self.check_target('start', 'impl.js')
        self.put('impl.js', 'export {run as worker} from "./index";')
        self.service.build()
        self.assertEqual(self.service.flow('start')['nodes'][1]['kind'], 'external')

    def test_package_scoped_methods(self):
        for ext, grammar, files in [
            ('java', 'java', ['package first; class Store { static void save(){} }',
                              'package second; class Store { static void save(){} }',
                              'import first.Store; class Api {void entry(){Store.save();}}']),
            ('kt', 'kotlin', ['package first\nobject Store {\n fun save(){}\n}',
                              'package second\nobject Store {\n fun save(){}\n}',
                              'import first.Store as Db\nfun entry(){Db.save()}']),
            ('cs', 'c_sharp', ['namespace First; class Store {public static void save(){}}',
                               'namespace Second; class Store {public static void save(){}}',
                               'using Db = First.Store; class Api {void entry(){Db.save();}}']),
            ('go', 'go', ['package first\nfunc Save(){}\n', 'package second\nfunc Save(){}\n',
                          'package api\nimport db "example.com/app/first"\nfunc entry(){db.Save()}\n']),
        ]:
            if not importlib.util.find_spec('tree_sitter_' + grammar):
                continue
            with self.subTest(language=ext):
                for path, code in zip(('first/Store', 'second/Store', 'Api'), files):
                    self.put(path + '.' + ext, code)
                self.service.build()
                entry = self.service.search('entry', path_prefix='Api.' + ext)['nodes'][0]
                self.check_target(entry['id'], 'first/Store.' + ext)
