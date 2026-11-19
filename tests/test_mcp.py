"""MCP server offline: handle() in process, stdio subprocess, HTTP POST /mcp. No LLM (scripted), no dense models."""
import json, os, re, shutil, subprocess, sys, tempfile, threading, time, unittest, urllib.request
from agentmem import config as C, transcripts as T, episode_store as ES, answer as Q, llm as L, mcp as M, server as SV
from agentmem.decisions import store as DS, files as FL

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = 'bbbbbbbb-0000-4000-8000-000000000002'
CONF = f'''
[data]
dir = "data"
[[sources]]
path = "{FIX}/claude"
glob = "**/*.jsonl"
[[projects]]
name = "todoapp"
match = ["/work/todoapp"]
[dense]
enabled = false
[server]
port = 18766
'''
META = {'_meta': {M.META_VERSION: M.PROTOCOL_VERSION}}

def build(tmp):
    p = os.path.join(tmp, 'agentmem.toml'); open(p, 'w').write(CONF)
    cfg = C.load(p); L.configure(data_dir=cfg['data']['dir']); pc = cfg.for_project('todoapp')     # data/todoapp/
    files = T.find(cfg); con = DS.connect(pc.p('decisions.db')); econ = ES.connect(pc.p('episodes.db'))
    DS.ingest(con, cfg, files, log=lambda *a: None)
    ES.ingest(econ, files, dict(con.execute('SELECT raw_path, project FROM sessions')).get, log=lambda *a: None)
    at = con.execute('SELECT ts FROM messages WHERE session_id=? AND seq=0', (B,)).fetchone()[0]
    con.execute("""INSERT INTO decisions(decision_id,session_id,decision,reason,alternatives,quote,msg_seq,decided_at,status,scope,step)
                   VALUES ('D-001',?,'저장소를 Postgres로 바꾼다.','동시 쓰기 락 에러','SQLite','저장소를 Postgres로 바꾸자.',0,?,'active','todoapp',1)""", (B, at))
    con.execute("INSERT INTO decisions_fts VALUES ('D-001','저장소를 Postgres로 바꾼다.')"); con.commit()
    FL.build(con, econ); con.close(); econ.close()
    return p, cfg

class Handle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); cls.path, cls.cfg = build(cls.tmp)
        SV.setup(cls.cfg, llm_on=False, dense_on=False, log=False)
    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp)

    def call(self, method, params=None, rid=1):
        return M.handle(self.cfg, {'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params if params is not None else dict(META)})
    def tool(self, name, args):
        r = self.call('tools/call', {**META, 'name': name, 'arguments': args})['result']
        self.assertEqual(json.loads(r['content'][0]['text']), json.loads(json.dumps(r['structuredContent'], default=str)))
        return r

    def test_discover_initialize_and_versions(self):
        self.assertIn(M.PROTOCOL_VERSION, self.call('server/discover')['result']['supportedVersions'])
        r = self.call('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 't'}})['result']
        self.assertEqual(r['protocolVersion'], '2025-06-18')
        self.assertEqual(self.call('tools/list', {})['result']['tools'][0]['name'], 'memory_ask')        # _meta optional
        self.assertEqual(self.call('tools/list', {'_meta': {M.META_VERSION: '1999-01-01'}})['error']['code'], -32022)
        self.assertIsNone(M.handle(self.cfg, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}))
        self.assertEqual(self.call('nope')['error']['code'], -32601)
        self.assertEqual(self.call('tools/call', {**META, 'name': 'memory_x', 'arguments': {}})['error']['code'], -32602)

    def test_tool_names_usable_by_claude_clients(self):
        for t in self.call('tools/list')['result']['tools']:
            self.assertRegex(t['name'], r'^[a-zA-Z0-9_-]{1,64}$'); self.assertTrue(t['annotations']['readOnlyHint'])

    def test_status_search_episode_file(self):
        st = self.tool('memory_status', {})['structuredContent']
        self.assertEqual(st['by_scope'], {'todoapp': 1})
        hits = self.tool('memory_search', {'query': 'Postgres 락 에러', 'scope': 'todoapp'})['structuredContent']['results']
        self.assertEqual(hits[0]['episode']['session_id'], B)
        self.assertEqual(hits[0]['episode']['messages']['L1']['decisions'][0]['id'], 'D-001')
        ep = self.tool('memory_episode', {'episode_id': f'{B}#1', 'detail': ['L1', 'L3'], 'l3_limit': 1})['structuredContent']
        self.assertEqual(len(ep['messages']['L3']['items']), 1)
        self.assertTrue(self.tool('memory_episode', {'episode_id': 'nope#1'})['isError'])
        f = self.tool('memory_file', {'file': 'db.py'})['structuredContent']
        self.assertEqual([d['id'] for d in f['decisions']], ['D-001']); self.assertIn('동시 쓰기 락 에러', f['decisions'][0]['why'])

    def test_ask(self):
        r = self.tool('memory_ask', {'question': '저장소는?'})
        self.assertTrue(r['isError']); self.assertEqual(r['structuredContent']['error']['code'], 'INDEX_UNAVAILABLE')   # llm off
        SV.CFG['llm'] = True
        saved = Q.llm
        Q.llm = lambda prompt, step, **kw: ({'answers': [{'id': 'D-001', 'evidence': '저장소를 Postgres로 바꾼다'}]} if step == 'query_answer'
                                            else {'answers': True, 'partial': False}, 0.0)
        try: out = self.tool('memory_ask', {'question': '저장소는 무엇으로 하기로 했나?', 'scope': 'todoapp'})['structuredContent']
        finally: Q.llm = saved; SV.CFG['llm'] = False
        self.assertEqual((out['status'], out['answer']['id']), ('found', 'D-001'))
        self.assertEqual(out['answer']['evidence']['episode_id'], f'{B}#1')

class Transports(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.tmp = tempfile.mkdtemp(); cls.path, cls.cfg = build(cls.tmp)
    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp)

    def test_stdio(self):
        msgs = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}},
                {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'memory_status', 'arguments': {}}}]
        p = subprocess.run([sys.executable, '-m', 'agentmem', '-c', self.path, 'mcp', '--no-llm', '--no-dense'], cwd=ROOT,
                           input=''.join(json.dumps(m) + '\n' for m in msgs) + 'not json\n', capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, PYTHONPATH=ROOT))
        out = [json.loads(l) for l in p.stdout.splitlines()]          # stdout carries JSON-RPC only
        self.assertEqual([o.get('id') for o in out], [1, 2, None])
        self.assertEqual(out[1]['result']['structuredContent']['sessions'], 2)
        self.assertEqual(out[2]['error']['code'], -32700)

    def test_http(self):
        threading.Thread(target=SV.serve, args=(self.cfg,), kwargs={'llm_on': False, 'dense_on': False, 'log': False}, daemon=True).start()
        for _ in range(50):
            try: urllib.request.urlopen('http://127.0.0.1:18766/v1/categories'); break
            except Exception: time.sleep(0.1)
        def post(body):
            req = urllib.request.Request('http://127.0.0.1:18766/mcp', json.dumps(body).encode(), {'Content-Type': 'application/json'})
            with urllib.request.urlopen(req) as r: return r.status, r.read()
        s, b = post({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/list', 'params': META})
        self.assertEqual((s, len(json.loads(b)['result']['tools'])), (200, 6))
        self.assertEqual(post({'jsonrpc': '2.0', 'method': 'notifications/initialized'}), (202, b''))
        with self.assertRaises(urllib.error.HTTPError) as e: urllib.request.urlopen('http://127.0.0.1:18766/mcp')   # no SSE: 405
        self.assertEqual((e.exception.code, e.exception.headers.get('Allow')), (405, 'POST'))

if __name__ == '__main__':
    unittest.main()
