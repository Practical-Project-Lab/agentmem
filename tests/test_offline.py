"""Offline tests: no LLM calls (scripted replies), no dense models. Run: python -m unittest discover tests"""
import json, os, shutil, sqlite3, tempfile, threading, time, unittest, urllib.request
from agentmem import config as C, transcripts as T, episode_store as ES, answer as Q
from agentmem.decisions import store as DS, extract as EX, supersede as SU, files as FL
from agentmem import llm as L

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
A, B = 'aaaaaaaa-0000-4000-8000-000000000001', 'bbbbbbbb-0000-4000-8000-000000000002'
CONF = f'''
[data]
dir = "data"
layout = "single"
[[sources]]
path = "{FIX}/claude"
glob = "**/*.jsonl"
[[sources]]
path = "{FIX}/omp"
[[projects]]
name = "todoapp"
match = ["/work/todoapp"]
[[projects]]
name = "notes"
match = ["notes"]
[dense]
enabled = false
'''

class Script:
    """fake llm(): replies chosen by the step name; records prompts"""
    def __init__(self, replies): self.replies, self.calls = replies, []
    def __call__(self, prompt, step, **kw):
        self.calls.append((step, prompt))
        for k, v in self.replies.items():
            if step.startswith(k): return (v(prompt) if callable(v) else v), 0.0
        raise AssertionError(f'unexpected llm step {step}')

def patch(script, *mods):
    for m in mods: m.llm = script

class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); p = os.path.join(cls.tmp, 'agentmem.toml'); open(p, 'w').write(CONF)
        cls.cfg = C.load(p); L.configure(data_dir=cls.cfg['data']['dir'])
        cls.files = T.find(cls.cfg)
        cls.con = DS.connect(cls.cfg.p('decisions.db')); cls.econ = ES.connect(cls.cfg.p('episodes.db'))
        cls.ing = DS.ingest(cls.con, cls.cfg, cls.files, log=lambda *a: None)
        scope = dict(cls.con.execute('SELECT raw_path, project FROM sessions'))
        cls.eps = ES.ingest(cls.econ, cls.files, scope.get, summaries=False, log=lambda *a: None)

    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp)

    def test_1_discovery_skips_subagents(self):
        self.assertEqual(len(self.files), 3)
        self.assertFalse(any('/subagents/' in f for f in self.files))

    def test_2_read_normalizes(self):
        t = T.read(os.path.join(FIX, 'claude', f'{A}.jsonl'))
        self.assertEqual((t['session_id'], t['cwd'], t['format']), (A, '/work/todoapp', 'claude-code'))
        self.assertEqual([m[0] for m in t['messages']], ['user', 'assistant', 'user', 'assistant', 'assistant'])  # tool results dropped
        o = T.read(os.path.join(FIX, 'omp', f'2026-03-05_cccccccc-0000-4000-8000-000000000003.jsonl'))
        self.assertEqual((o['format'], o['cwd'], len(o['messages'])), ('omp', '/work/notes', 3))

    def test_3_scope_rules_and_idempotent_ingest(self):
        self.assertEqual(dict(self.con.execute('SELECT session_id, project FROM sessions')),
                         {A: 'todoapp', B: 'todoapp', 'cccccccc-0000-4000-8000-000000000003': 'notes'})
        again = DS.ingest(self.con, self.cfg, self.files, log=lambda *a: None)
        self.assertEqual((again['unchanged'], again['messages_added']), (3, 0))
        self.assertEqual(ES.ingest(self.econ, self.files, None, log=lambda *a: None)['transcripts_changed'], 0)

    def test_4_masking(self):
        self.assertEqual(T.mask('token = abc123 and sk-' + 'x' * 24), 'token = [MASKED]')         # to the end of the line
        self.assertEqual(T.mask('key sk-' + 'x' * 24), 'key [MASKED_API_KEY]')

    def test_5_lifecycle_with_scripted_llm(self):
        con = self.con
        def extract_reply(prompt):
            if A[:8] in prompt:
                return {'decisions': [
                    {'decision': '저장소는 SQLite를 쓴다.', 'reason': '단일 사용자 로컬 실행', 'alternatives': 'Postgres', 'msg_seq': 2,
                     'quote': '좋아, 저장소는 SQLite로 가자.', 'relation': 'new'},
                    {'decision': '스키마 변경은 alembic으로 관리한다.', 'reason': '', 'alternatives': '수동 ALTER', 'msg_seq': 2,
                     'quote': '스키마 변경은 alembic으로 관리하고', 'relation': 'new'},
                    {'decision': '지어낸 결정', 'msg_seq': 3, 'quote': '이 문장은 대화에 없다', 'relation': 'new'}]}
            if B[:8] in prompt:
                return {'decisions': [
                    {'decision': '저장소를 Postgres로 바꾼다.', 'reason': '동시 쓰기 락 에러', 'alternatives': 'SQLite', 'msg_seq': 0,
                     'quote': '저장소를 Postgres로 바꾸자.', 'relation': 'supersedes:D-001'},
                    {'decision': '테스트는 pytest-postgresql 픽스처로 실제 Postgres에서 돌린다.', 'reason': '', 'alternatives': '목 DB', 'msg_seq': 2,
                     'quote': 'pytest-postgresql 픽스처를 쓰는 걸로', 'relation': 'new'}]}
            return {'decisions': [{'decision': 'CLI 인자 파싱은 click을 쓴다.', 'reason': '서브커맨드 증가', 'alternatives': 'argparse',
                                   'msg_seq': 0, 'quote': 'argparse에서 click으로 바꾸자', 'relation': 'new'}]}
        s = Script({'extract': extract_reply, 'compete': {'groups': []},
                    'confirm': lambda p: {'pairs': [{'new': 'D-004', 'old': 'D-001', 'supersedes': True}]}})
        patch(s, EX, SU)
        st = EX.extract(con, 1, log=lambda *a: None)
        self.assertEqual((st['windows'], st['rejected'], st['supersedes']), (3, 1, 1))
        order = [p for step, p in s.calls if step.startswith('extract')]
        self.assertIn(A[:8], order[0]); self.assertIn('cccccccc', order[1]); self.assertIn(B[:8], order[2])   # global time order
        ids = dict(con.execute('SELECT decision, decision_id FROM decisions'))
        self.assertEqual(ids['저장소를 Postgres로 바꾼다.'], 'D-004')
        self.assertEqual(con.execute("SELECT status FROM decisions WHERE decision_id='D-004'").fetchone()[0], 'pending')
        SU.competing(con, 1); r = SU.confirm(con, 1)
        self.assertEqual(r['confirmed'], 1)
        self.assertEqual(con.execute("SELECT status, superseded_by FROM decisions WHERE decision_id='D-001'").fetchone(), ('superseded', 'D-004'))
        self.assertEqual(Q.chain(con, 'D-001'), ['D-001', 'D-004'])
        self.assertEqual(con.execute("SELECT count(*) FROM decisions WHERE status='pending'").fetchone()[0], 0)
        # watermark: a second extract has nothing to do
        self.assertEqual(EX.extract(con, 2, log=lambda *a: None)['windows'], 0)
        # file links from the episode store
        FL.build(con, self.econ)
        src = {(d, f.split('/')[-1], s_) for d, f, s_ in con.execute('SELECT decision_id, file, source FROM decision_files')}
        self.assertIn(('D-004', 'db.py', 'edit_after'), src)
        self.assertIn(('D-005', 'conftest.py', 'edit_after'), src)
        # answering: one full answer through the chain, one partial pick demoted
        def answerer(prompt):
            return {'answers': [{'id': 'D-001', 'evidence': '저장소는 SQLite를 쓴다'}, {'id': 'D-005', 'evidence': 'pytest-postgresql 픽스처로'}]}
        def verifier(prompt):
            return {'answers': True, 'partial': 'pytest' in prompt.split('선택된 결정:')[1]}
        s2 = Script({'query_answer': answerer, 'query_verify': verifier}); patch(s2, Q)
        res, hits, q = Q.ask(con, '저장소와 테스트 DB는 무엇으로 하기로 했나?', scope='todoapp')
        self.assertEqual(res['status'], 'found'); self.assertEqual(res['answer'], 'D-004')
        self.assertEqual(res['chain'], ['D-001', 'D-004'])
        self.assertEqual([x['id'] for x in res['partial_candidates']], ['D-005'])
        self.assertIn('이전 결정(나중에 바뀜)', Q.why_block(con, 'D-004')['spec_line'])
        # fails closed: evidence not copied from the decision
        s3 = Script({'query_answer': {'answers': [{'id': 'D-002', 'evidence': '전혀 다른 문장'}]}, 'query_verify': {'answers': True}}); patch(s3, Q)
        self.assertEqual(Q.ask(con, 'alembic 쓰나?', scope='todoapp')[0]['answer'], '모름')

class Server(unittest.TestCase):
    def test_server_without_llm(self):
        tmp = tempfile.mkdtemp(); p = os.path.join(tmp, 'agentmem.toml'); open(p, 'w').write(CONF + '\n[server]\nport = 18765\n')
        cfg = C.load(p); L.configure(data_dir=cfg['data']['dir'])
        files = T.find(cfg); con = DS.connect(cfg.p('decisions.db')); DS.ingest(con, cfg, files, log=lambda *a: None)
        ES.ingest(ES.connect(cfg.p('episodes.db')), files, None, log=lambda *a: None)
        from agentmem import server
        threading.Thread(target=server.serve, args=(cfg,), kwargs={'llm_on': False, 'dense_on': False}, daemon=True).start()
        for _ in range(50):
            try: urllib.request.urlopen('http://127.0.0.1:18765/v1/categories'); break
            except Exception: time.sleep(0.1)
        def post(path, body):
            req = urllib.request.Request('http://127.0.0.1:18765' + path, json.dumps(body).encode(), {'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e: return e.code, json.loads(e.read())
        s, r = post('/v1/search', {'query': 'Postgres 락 에러', 'category_mode': 'ignore'})
        self.assertEqual(s, 200); self.assertEqual(r['results'][0]['episode']['session_id'], B)
        self.assertEqual(post('/v1/answer', {'query': 'DB?'})[0], 503)
        log = [json.loads(l) for l in open(cfg.p('query_log.jsonl'))]
        self.assertEqual(log[0]['endpoint'], 'search')
        shutil.rmtree(tmp)

if __name__ == '__main__':
    unittest.main()
