"""Cross-file integration links are derived again on every changed snapshot."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from code_graph.service import Service, byte_size
from code_graph.mcp import Server

PARSERS = all(importlib.util.find_spec('tree_sitter_' + lang)
              for lang in ('javascript', 'typescript', 'c_sharp'))


class LinkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = Service(self.root)

    def put(self, file, code):
        (self.root / file).write_text(code)

    def demo(self):
        shutil.copytree(Path(__file__).resolve().parents[1] / 'examples/flow-demo', self.root,
                        dirs_exist_ok=True, ignore=shutil.ignore_patterns('.code-graph'))
        self.service.build()

    def test_python_static_routes_events_and_incremental_relink(self):
        self.put('client.py', 'def load(): requests.get("/items")\n')
        self.put('api.py', '@app.get("/items")\ndef index(): bus.publish("loaded", 1)\n')
        self.put('events.py', '@bus.subscribe("loaded")\ndef receive(msg): pass\n')
        self.service.build()
        graph = self.service.flow('load', depth=6)
        self.assertEqual([e['relation'] for e in graph['edges']], ['http', 'handles', 'publishes', 'handles'])
        self.assertEqual(graph['nodes'][-1]['label'], 'receive')
        self.put('second.py', '@app.get("/items")\ndef other(): pass\n')
        self.assertEqual(self.service.build()['reused_files'], 3)
        graph = self.service.flow('load')
        self.assertEqual(len(graph['nodes']), 2)
        self.assertEqual(graph['edges'][0]['resolution'], 'ambiguous')
        self.assertEqual(len(graph['edges'][0]['candidates']), 2)
        (self.root / 'second.py').unlink()
        self.put('api.py', '@app.post("/items")\ndef index(): pass\n')
        self.service.build()
        self.assertEqual(self.service.flow('load')['edges'][0]['resolution'], 'external_or_unresolved')

    def test_reflection_requires_literal_and_known_type(self):
        self.put('app.py', '''class Store:
    def save(self): pass
def start(db: Store): getattr(db, "save")()
def dynamic(db, key): getattr(db, key)()
def unknown(db): getattr(db, "save")()
''')
        self.service.build()
        result = self.service.flow('start')
        self.assertIn('reflection_hint', [e['resolution'] for e in result['edges']])
        for name in ['dynamic', 'unknown']:
            self.assertNotIn('Store.save', [n.get('qualified') for n in self.service.flow(name)['nodes']])

    @unittest.skipUnless(PARSERS, 'install .[parsers]')
    def test_end_to_end_mcp_and_reverse(self):
        self.demo()
        server = Server(self.root)
        server.handle({'jsonrpc': '2.0', 'method': 'initialize', 'id': 1})
        response = server.handle({'jsonrpc': '2.0', 'method': 'tools/call', 'id': 2, 'params': {
            'name': 'graph_flow', 'arguments': {'query': 'checkout', 'depth': 9, 'include_hints': True}}})
        graph = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(graph['nodes'][-1]['qualified'], 'ReceiptConsumer.PrintReceipt')
        self.assertTrue({'route_hint', 'topic_hint', 'di_hint'} <= {e['resolution'] for e in graph['edges']})
        self.assertEqual(next(e for e in graph['edges'] if e['relation'] == 'dispatches')['file'], 'Setup.cs')
        self.assertEqual(self.service.flow('checkout', include_hints=False)['edges'], [])
        route = self.service.path('checkout', 'ReceiptConsumer.PrintReceipt', directed=True,
                                  relations=['http', 'handles', 'calls', 'dispatches', 'publishes'])
        self.assertEqual(route['hops'], 7)
        self.assertEqual([e['target'] for e in route['edges']], [n['id'] for n in route['nodes'][1:]])
        self.assertIsNone(self.service.path('checkout', 'ReceiptConsumer.PrintReceipt',
                                            directed=True, relations=['calls'])['hops'])
        reverse = self.service.flow('ReceiptConsumer.PrintReceipt', direction='incoming', depth=9)
        self.assertIn('checkout', [n['label'] for n in reverse['nodes']])
        small = self.service.flow('checkout', depth=9, max_bytes=1024)
        self.assertTrue(small['truncated'])
        self.assertLessEqual(byte_size(small), 1024)

    @unittest.skipUnless(PARSERS, 'install .[parsers]')
    def test_compact_matches_full_trace(self):
        self.demo()
        for direction, query in [('outgoing', 'checkout'), ('incoming', 'ReceiptConsumer.PrintReceipt')]:
            full = self.service.flow(query, direction=direction, depth=8)
            small = self.service.flow(query, direction=direction, depth=8, compact=True, max_bytes=2400)
            self.assertFalse(small['truncated'])
            self.assertLess(byte_size(small), byte_size(full))
            self.assertEqual([n[-1] for n in small['nodes']], [n['id'] for n in full['nodes']])
            self.assertEqual(len(small['edges']), len(full['edges']))
            for row, edge in zip(small['edges'], full['edges']):
                a, b, rel, file, line, col, resolution = row
                self.assertEqual((small['nodes'][a][-1], small['nodes'][b][-1], rel, small['files'][file],
                                  line, col, resolution), tuple(edge.get(k) for k in
                                  ('source', 'target', 'relation', 'file', 'line', 'column_number', 'resolution')))

    @unittest.skipUnless(PARSERS, 'install .[parsers]')
    def test_di_ambiguity_and_override(self):
        self.demo()
        self.put('Second.cs', 'class Other : IOrders { public void Save(){} }')
        self.service.build()
        self.assertEqual(self.service.flow('IOrders.Save')['nodes'][1]['qualified'], 'Orders.Save')
        self.put('Setup.cs', 'services.AddSingleton<IOrders, Orders>(); services.AddTransient<IOrders, Other>();')
        self.service.build()
        edge = self.service.flow('IOrders.Save')['edges'][0]
        self.assertEqual(edge['resolution'], 'ambiguous')
        self.assertEqual(len(edge['candidates']), 2)
        (self.root / 'Setup.cs').unlink()
        (self.root / 'Second.cs').unlink()
        self.service.build()
        self.assertEqual(self.service.flow('IOrders.Save')['edges'][0]['resolution'], 'override_hint')

    @unittest.skipUnless(PARSERS, 'install .[parsers]')
    def test_inline_callbacks_and_dynamic_urls(self):
        self.put('app.js', '''function send(){fetch("/ok");}
app.get("/ok", (req,res) => { bus.emit("ready", req); });
bus.on("ready", () => finish());
function finish(){}
function skip(path){fetch(path); fetch("/ok", { method: verb });}
// app.get("/ok", finish)
''')
        self.service.build()
        graph = self.service.flow('send', depth=8)
        self.assertEqual(graph['nodes'][-1]['label'], 'finish')
        self.assertNotIn('http', [e['relation'] for e in self.service.flow('skip')['edges']])

    @unittest.skipUnless(PARSERS, 'install .[parsers]')
    def test_controller_and_reflection(self):
        self.put('app.cs', '''[Route("api")]
class Api {
    [HttpGet("list")]
    public void List(){ typeof(Store).GetMethod("Load").Invoke(null, null); }
}
class Store { public static void Load(){} }''')
        self.put('ui.ts', 'function load(){ axios.get("/api/list"); }')
        self.service.build()
        graph = self.service.flow('load', depth=5)
        self.assertIn('Store.Load', [n.get('qualified') for n in graph['nodes']])
