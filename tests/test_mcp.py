import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from code_graph.mcp import Server, TOOLS, serve

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'code_graph.py'


def request(method, params=None, request_id=1):
    return {'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params or {}}


class McpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'app.py').write_text('def sample(): return 42\n')
        self.server = Server(self.root)
        self.server.handle(request('initialize', {'protocolVersion': '2025-11-25', 'clientInfo': {'name': 'test', 'version': '1'}, 'capabilities': {}}))

    def call(self, name, arguments=None):
        return self.server.handle(request('tools/call', {'name': name, 'arguments': arguments or {}}))

    def test_discovery_and_all_tools(self):
        names = [t['name'] for t in self.server.handle(request('tools/list'))['result']['tools']]
        self.assertEqual(len(names), 8)
        self.assertIn('graph_context', names)
        self.assertFalse(self.call('graph_build')['result']['isError'])
        for name, arguments in [
            ('graph_flow', {'query': 'sample'}), ('graph_status', {}), ('graph_map', {}), ('graph_search', {'query': 'sample'}),
            ('graph_context', {'query': 'sample', 'max_bytes': 2048}),
            ('graph_read', {'file': 'app.py'}), ('graph_path', {'source': 'sample', 'target': 'sample'})]:
            with self.subTest(name=name):
                result = self.call(name, arguments)['result']
                self.assertFalse(result['isError'], result)
                self.assertEqual(len(result['content']), 1)
                json.loads(result['content'][0]['text'])

    def test_compact_flow(self):
        self.call('graph_build')
        result = self.call('graph_flow', {'query': 'sample', 'compact': True, 'max_bytes': 2048})['result']
        payload = result['content'][0]['text']
        data = json.loads(payload)
        self.assertEqual(data['format'], 'compact')
        self.assertEqual(data['files'][data['nodes'][0][2]], 'app.py')
        self.assertEqual(data['budget']['bytes'], len(payload.encode()))

    def test_invalid_parameters_and_unknown_tools_are_protocol_errors(self):
        for name, arguments in [('absent', {}), ('graph_context', {}), ('graph_context', {'query': 'sample', 'depth': True}),
                                 ('graph_status', {'root': '/etc'}), ('graph_search', {'query': ''})]:
            self.assertEqual(self.call(name, arguments)['error']['code'], -32602)

    def test_missing_graph_is_a_tool_error(self):
        result = self.call('graph_context', {'query': 'sample'})['result']
        self.assertTrue(result['isError'])
        self.assertIn('Graph missing', result['content'][0]['text'])

    def test_build_exposes_incremental_and_full_modes(self):
        first = json.loads(self.call('graph_build')['result']['content'][0]['text'])
        unchanged = json.loads(self.call('graph_build')['result']['content'][0]['text'])
        forced = json.loads(self.call('graph_build', {'full': True})['result']['content'][0]['text'])
        self.assertEqual(first['parsed_files'], 1)
        self.assertTrue(unchanged['unchanged'])
        self.assertEqual(first['generation'], unchanged['generation'])
        self.assertEqual(forced['parsed_files'], 1)
        self.assertEqual(forced['reused_files'], 0)

    def test_no_response_for_notifications_and_invalid_json_recovers(self):
        stream = io.StringIO('not json\n' + json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}) + '\n' + json.dumps(request('ping')) + '\n')
        out = io.StringIO()
        serve(self.root, stream, out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]['error']['code'], -32700)
        self.assertEqual(replies[1]['result'], {})

    def test_subprocess_has_clean_stdout_and_uses_explicit_root(self):
        messages = [request('initialize', {'protocolVersion': '2025-06-18'}),
                    request('tools/call', {'name': 'graph_build'}, 2),
                    request('tools/call', {'name': 'graph_context', 'arguments': {'query': 'sample'}}, 3)]
        process = subprocess.run([sys.executable, str(SCRIPT), '--root', str(self.root), 'serve'],
                                 input=''.join(json.dumps(m) + '\n' for m in messages), text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd='/tmp', timeout=30)
        self.assertEqual(process.returncode, 0, process.stderr)
        replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([r['id'] for r in replies], [1, 2, 3])
        self.assertEqual(replies[0]['result']['protocolVersion'], '2025-06-18')
        payload = json.loads(replies[2]['result']['content'][0]['text'])
        self.assertEqual(payload['nodes'][0]['label'], 'sample')

    def test_unsupported_protocol_negotiates_a_supported_version(self):
        result = self.server.handle(request('initialize', {'protocolVersion': '9999-01-01'}))['result']
        self.assertEqual(result['protocolVersion'], '2025-11-25')

    def test_invalid_request_is_handled(self):
        self.assertEqual(self.server.handle([])['error']['code'], -32600)
        self.assertEqual(self.server.handle(request('tools/list', request_id=[]))['error']['code'], -32600)


if __name__ == '__main__':
    unittest.main()
