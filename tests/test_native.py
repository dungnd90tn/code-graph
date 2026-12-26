"""End-to-end C, C++ and legacy Windows source navigation."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from code_graph.service import Service
from code_graph.mcp import Server


@unittest.skipUnless(all(importlib.util.find_spec(m) for m in
                         ('tree_sitter', 'tree_sitter_cpp', 'tree_sitter_c')), 'install .[parsers]')
class NativeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service = Service(self.root)

    def put(self, file, text, encoding='utf-8'):
        path = self.root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode(encoding))

    def demo(self):
        shutil.copytree(Path(__file__).resolve().parents[1] / 'examples/cpp-demo', self.root,
                        dirs_exist_ok=True, ignore=shutil.ignore_patterns('.code-graph'))
        self.assertEqual(self.service.build()['coverage']['file_level_count'], 0)

    def test_cross_file_receiver_and_inheritance(self):
        self.demo()
        self.assertEqual(self.service.path('execute', 'calculate', directed=True)['hops'], 2)
        self.assertEqual([n['label'] for n in self.service.flow('demo::Worker::run')['nodes']],
                         ['run', 'calculate'])
        self.assertEqual([n['label'] for n in self.service.flow('check')['nodes']], ['check', 'valid'])
        result = self.service.context('demo::Worker', relations=['inherits'])
        self.assertEqual([n['qualified'] for n in result['nodes']], ['demo::Worker', 'demo::Base'])
        methods = self.service.search('demo::Worker::run', kind='method')['nodes']
        self.assertEqual({n['metadata']['definition'] for n in methods if n['qualified'] == 'demo::Worker::run'},
                         {True, False})
        self.assertEqual(self.service.path('check', 'valid', directed=True)['hops'], 1)
        self.assertEqual(self.service.search('Record', kind='struct')['nodes'][0]['label'], 'Record')

    def test_mcp_include_graph(self):
        self.demo()
        server = Server(self.root)
        server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
        response = server.handle({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
            'name': 'graph_context', 'arguments': {'query': 'Worker.cpp', 'relations': ['includes']}}})
        result = json.loads(response['result']['content'][0]['text'])
        self.assertEqual([e['resolution'] for e in result['edges']],
                         ['unique_syntax_candidate', 'external_or_unresolved'])
        self.assertIn('include/Worker.h', [n.get('file') for n in result['nodes']])

    def test_include_order_and_rebinding(self):
        self.put('src/file.cc', '#include "Sub\\Thing.H"\n#include <other.h>\n#include HEADER\n')
        self.put('src/sub/thing.h', '#pragma once\n')
        self.put('a/other.h', '#pragma once\n')
        self.put('b/other.h', '#pragma once\n')
        self.service.build()
        def includes():
            return self.service.context('file.cc', relations=['includes'])
        self.assertEqual([e['resolution'] for e in includes()['edges']],
                         ['unique_syntax_candidate', 'ambiguous', 'external_or_unresolved'])
        self.put('code-graph.json', '{"cpp_include_dirs":["b","a"]}')
        self.assertEqual(self.service.build()['parsed_files'], 0)
        self.assertIn('b/other.h', [n.get('file') for n in includes()['nodes']])
        (self.root / 'b/other.h').unlink()
        self.service.build()
        self.assertIn('a/other.h', [n.get('file') for n in includes()['nodes']])

    def test_ansi_crlf_and_mfc(self):
        self.put('dlg.cpp', '// Café – résumé\r\nclass Dialog {\r\n DECLARE_DYNAMIC(Dialog)\r\n'
                 'public:\r\n afx_msg void OnClick() { /* coût */ save(); }\r\n};\r\n'
                 'BEGIN_MESSAGE_MAP(Dialog, Base)\r\n ON_WM_PAINT()\r\nEND_MESSAGE_MAP()\r\n', 'cp1252')
        self.service.build()
        self.assertEqual(self.service.read('dlg.cpp', 1, 1)['snippets'][0]['text'], '// Café – résumé')
        result = self.service.context('Dialog::OnClick')
        self.assertEqual(result['nodes'][0]['line'], 5)
        self.assertIn('afx_msg void OnClick() { /* coût */', result['snippets'][0]['text'])
        self.assertEqual(self.service.search('dlg.cpp', kind='file')['nodes'][0]['metadata']['encoding'], 'cp1252')

    def test_codepage_override_and_bom(self):
        self.put('text.c', '// Đơn\nint f(void) {return 1;}\n', 'cp1258')
        self.put('utf.hxx', '// 日本語\nstruct A {};\n', 'utf-8-sig')
        self.service.build()
        self.put('code-graph.json', '{"cpp_encoding":"cp1258"}')
        self.assertEqual(self.service.status()['state'], 'STALE')
        self.assertEqual(self.service.build()['parsed_files'], 2)
        self.assertEqual(self.service.read('text.c', 1, 1)['snippets'][0]['text'], '// Đơn')
        self.assertEqual(self.service.read('utf.hxx', 1, 1)['snippets'][0]['text'], '// 日本語')

    def test_templates_constructors_and_overloads(self):
        self.put('engine.hpp', '''template<class T> struct Base {};
struct Other {};
class A : public Base<int>, private Other {
public: A() {} ~A() {} int f(int); int f(double);
void test(){ f(1); f(2); }
};
int A::f(int n){return n;}
''')
        self.service.build()
        self.assertEqual(len(self.service.context('A', relations=['inherits'])['edges']), 2)
        calls = self.service.context('A::test', relations=['calls'])['edges']
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(e['resolution'] == 'ambiguous' and len(e['candidates']) == 2 for e in calls))
        self.assertEqual(self.service.search('A::~A')['nodes'][0]['qualified'], 'A::~A')

    def test_export_macro_and_msvc_modifiers(self):
        self.put('lib.cpp', 'class LIB_API Widget sealed : public Base { public: void go() {} };\n'
                 'void call(Widget& widget){ widget.go(); }')
        self.service.build()
        self.assertEqual(self.service.path('call', 'Widget::go', directed=True)['hops'], 1)
        self.assertEqual(self.service.search('Widget', kind='class')['nodes'][0]['label'], 'Widget')

    def test_header_c_and_invalid_syntax(self):
        self.put('code-graph.json', '{"cpp_header_language":"c"}')
        self.put('api.h', 'int handle(void);\n')
        self.put('api.c', '#include "api.h"\nint handle(void){return 1;}\n')
        first = self.service.build()
        self.assertEqual(self.service.search('api.h', kind='file')['nodes'][0]['metadata']['language'], 'c')
        self.put('api.c', 'int handle( { }')
        with self.assertRaisesRegex(ValueError, 'syntax error'):
            self.service.build()
        self.assertEqual(self.service.status()['generation'], first['generation'])

    def test_incremental_method_reclassification(self):
        self.put('impl.cxx', 'void C::run() {}')
        self.put('api.hh', 'class C {};')
        self.service.build()
        self.assertEqual(self.service.search('C::run')['nodes'][0]['kind'], 'method')
        self.put('api.hh', 'namespace C {}')
        self.assertEqual(self.service.build()['reused_files'], 1)
        self.assertEqual(self.service.search('C::run')['nodes'][0]['kind'], 'function')
