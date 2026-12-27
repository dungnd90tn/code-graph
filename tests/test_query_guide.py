"""Run the query guide's CLI and MCP recipes against the shipped source demo."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from code_graph.cli import main
from code_graph.mcp import Server

DEMO = Path(__file__).resolve().parents[1] / 'examples' / 'query-demo'


class QueryGuideTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'demo'
        shutil.copytree(DEMO, self.root, ignore=shutil.ignore_patterns('.code-graph', '__pycache__'))
        self.run_cli('build')

    def run_cli(self, *arguments):
        with redirect_stdout(io.StringIO()) as output:
            code = main(['--root', str(self.root), *arguments])
        self.assertEqual(code, 0, output.getvalue())
        return json.loads(output.getvalue())

    def test_find_context_callers_dependencies_path_and_source(self):
        self.assertEqual(self.run_cli('status')['state'], 'FRESH')
        self.assertTrue(self.run_cli('map')['nodes'])
        result = self.run_cli('search', 'PaymentService.process')
        node = result['nodes'][0]
        self.assertEqual((node['qualified'], node['file'], node['line'], node['end_line']),
                         ('PaymentService.process', 'services/payments.py', 7, 10))
        context = self.run_cli('context', 'PaymentService.process', '--depth', '1', '--max-bytes', '8000')
        self.assertTrue(context['snippets'])
        callers = self.run_cli('context', 'PaymentService.process', '--direction', 'incoming', '--relations', 'calls')
        self.assertTrue({'checkout', 'submit_payment'} <= {n['label'] for n in callers['nodes']})
        dependencies = self.run_cli('context', 'PaymentService.process', '--direction', 'outgoing', '--relations', 'calls')
        self.assertIn('validate_payment', {n['label'] for n in dependencies['nodes']})
        store = next(n for n in dependencies['nodes'] if n['label'] == 'save_payment')
        self.assertEqual(store['file'], 'services/storage.py')
        self.assertTrue(any(e['target'] == store['id'] and e['resolution'] == 'import_candidate'
                            for e in dependencies['edges']))
        self.assertEqual(self.run_cli('path', 'PaymentService.process', 'validate_payment', '--directed')['hops'], 1)
        snippet = self.run_cli('read', 'services/payments.py', '--line', '6', '--end-line', '10')['snippets'][0]
        self.assertIn('return save_payment(amount)', snippet['text'])

    def test_scope_duplicate_ids_document_search_and_budgets(self):
        frontend = self.run_cli('search', 'submit_payment', '--corpus', 'frontend')
        self.assertEqual(frontend['nodes'][0]['file'], 'ui/payment_form.py')
        duplicates = self.run_cli('search', 'save_payment', '--kind', 'function')
        self.assertEqual(len([n for n in duplicates['nodes'] if n['label'] == 'save_payment']), 2)
        scoped = self.run_cli('search', 'save_payment', '--path-prefix', 'services/storage.py', '--kind', 'function')
        self.assertEqual(len(scoped['nodes']), 1)
        node_id = scoped['nodes'][0]['id']
        self.assertEqual(self.run_cli('context', node_id)['seeds'], [node_id])
        docs = self.run_cli('search', 'retry policy', '--corpus', 'documentation')
        self.assertEqual(docs['nodes'][0]['label'], 'Retry policy')
        context = self.run_cli('context', 'PaymentService.process', '--corpus', 'backend', '--path-prefix', 'services',
                               '--depth', '1', '--limit', '12', '--max-bytes', '6000')
        self.assertTrue(all(n.get('file', 'services').startswith('services') for n in context['nodes']))
        no_source = self.run_cli('context', 'PaymentService.process', '--no-source', '--max-bytes', '3000')
        self.assertFalse(no_source['snippets'])
        estimated = self.run_cli('context', 'PaymentService.process', '--budget-tokens', '1500')
        self.assertLessEqual(estimated['budget']['bytes'], 6000)

    def test_mcp_query_examples_use_real_tool_schemas(self):
        server = Server(self.root)
        server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}})
        calls = [
            ('graph_context', {'query': 'PaymentService.process', 'depth': 1, 'direction': 'outgoing', 'relations': ['calls'],
                               'limit': 12, 'max_bytes': 6000, 'include_source': True}),
            ('graph_search', {'query': 'save_payment', 'path_prefix': 'services', 'kind': 'function', 'limit': 10}),
            ('graph_read', {'file': 'services/payments.py', 'line': 6, 'end_line': 10, 'max_bytes': 3000}),
        ]
        for name, arguments in calls:
            with self.subTest(tool=name):
                response = server.handle({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                          'params': {'name': name, 'arguments': arguments}})
                self.assertNotIn('error', response)
                self.assertFalse(response['result']['isError'], response)
                payload = json.loads(response['result']['content'][0]['text'])
                self.assertEqual(payload['freshness'], 'FRESH')


if __name__ == '__main__':
    unittest.main()
