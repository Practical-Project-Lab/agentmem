"""Review of ea18cc8: stores masked with older rules are re-masked, secret fields / flags are masked, project folders are
one-to-one, a running server sees stores an update made, and update --plan counts windows an interrupted extract left."""
import json, os, re, shutil, sqlite3, tempfile, time, unittest
from agentmem import config as C, pipeline as P, server as SV, llm as L, episode_store as ES
from agentmem.decisions import store as DS
from agentmem.decisions.extract import build_windows
from agentmem import mask as M
from agentmem.mask import mask, mask_deep, MASK_VERSION

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
CONF = f'''
[data]
dir = "data"
[[sources]]
path = "{FIX}/claude"
glob = "**/*.jsonl"
[[sources]]
path = "{FIX}/omp"
[[projects]]
name = "todoapp"
match = ["/work/todoapp"]
[[projects]]
name = "team/notes"
match = ["notes"]
[episodes]
summaries = false
[dense]
enabled = false
'''
QUIET = lambda *a: None

def load(tmp, conf=CONF):
    p = os.path.join(tmp, 'agentmem.toml'); open(p, 'w').write(conf)
    cfg = C.load(p); L.configure(data_dir=cfg.root()); return cfg

class Masking(unittest.TestCase):
    def test_flags_and_assignments(self):
        for raw, gone in [('login --password hunter2-fake', 'hunter2-fake'), ('export DB_PASSWORD=abc123', 'abc123'),
                          ('{"password": "hunter2", "n": 1}', 'hunter2'), ("token='abc'", 'abc'), ('mysql -u root -psecret1 db', 'secret1'),
                          ('curl -H "Authorization: Bearer abcdefgh12345"', 'abcdefgh12345'), ('git clone https://bob:pw123@example.com/x', 'pw123'),
                          ('--api-key "xyz 1" next', 'xyz 1')]:
            m = mask(raw); self.assertNotIn(gone, m, raw); self.assertEqual(mask(m), m, 'masking twice changes nothing')
        for keep in ('mkdir -p foo', 'tokenizer=bert max_tokens=100 token_count=3', '--token-file a.txt'):
            self.assertEqual(mask(keep), keep)

    def test_secret_field_names(self):
        x = mask_deep({'password': 'hunter2-fake', 'env': {'GITHUB_TOKEN': 'x1'}, 'client-secret': 42, 'max_tokens': 100,
                       'token': True, 'cmd': 'login --password hunter2-fake', 'credentials': {'user': 'bob'}})
        self.assertEqual((x['password'], x['env']['GITHUB_TOKEN'], x['client-secret']), ('[MASKED]',) * 3)
        self.assertEqual((x['max_tokens'], x['token'], x['credentials']), (100, True, {'user': 'bob'}))
        self.assertNotIn('hunter2', json.dumps(x))

V1 = [(re.compile(r'sk-[A-Za-z0-9_\-]{20,}'), '[MASKED_API_KEY]'),           # the rules before #13
      (re.compile(r'(?i)\b(api[_-]?key|secret|token|password|passwd|pwd)\b(\s*[:=]\s*)\S+'), r'\1\2[MASKED]')]
SID = 'eeeeeeee-0000-4000-8000-0000000000b1'

def pi_msg(i, p, role, text, ts):
    return {'type': 'message', 'id': i, 'parentId': p, 'timestamp': ts, 'message': {'role': role, 'content': [{'type': 'text', 'text': text}]}}

class Remask(unittest.TestCase):
    """collected with the older rules, then upgraded: what the old rules left of a secret must go, and the next turn
    must not look like a changed conversation (no rewind, decisions stay active)"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); sess = os.path.join(self.tmp, 'sessions'); os.makedirs(sess)
        self.f = os.path.join(sess, f'2026-03-08T09-00-00_{SID}.jsonl')
        self.head = [{'type': 'session', 'version': 3, 'id': SID, 'timestamp': '2026-03-08T09:00:00Z', 'cwd': '/work/todoapp'},
                     pi_msg('e1', None, 'user', 'DB 접속 정보야. password: hunter 2 fake\n이걸로 저장소는 SQLite로 하자', '2026-03-08T09:00:05Z'),
                     pi_msg('a1', 'e1', 'assistant', 'SQLite로 하겠습니다.', '2026-03-08T09:00:10Z')]
        self.write(self.head)
        self.cfg = load(self.tmp, f'[data]\ndir = "data"\n[[sources]]\npath = "{sess}"\n[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n'
                                  '[episodes]\nsummaries = false\n[dense]\nenabled = false\n')
        self.pc = self.cfg.for_project('todoapp')
        rules = M.SECRET[:]; M.SECRET[:] = V1; ES.MASK_VERSION = DS.MASK_VERSION = 1
        try:
            P.update(self.cfg, ['ingest', 'episodes'], log=QUIET)
            d = sqlite3.connect(self.pc.p('decisions.db'))
            d.execute("INSERT INTO decisions(decision_id,session_id,decision,quote,msg_seq,decided_at,status,scope) VALUES "
                      "('D-001',?,'저장소는 SQLite (password: [MASKED] 2 fake)','password: [MASKED] 2 fake',0,'2026-03-08T09:00:05Z','active','todoapp')", (SID,))
            d.execute("INSERT INTO decisions_fts VALUES ('D-001','저장소는 SQLite (password: [MASKED] 2 fake)')")
            e = sqlite3.connect(self.pc.p('episodes.db'))
            e.execute("UPDATE episodes SET summary='비밀번호 [MASKED] 2 fake 로 접속'"); e.commit(); e.close()
            d.execute('UPDATE sessions SET extracted_upto=1'); d.commit(); d.close()
        finally: M.SECRET[:] = rules; ES.MASK_VERSION = DS.MASK_VERSION = MASK_VERSION
    def tearDown(self): shutil.rmtree(self.tmp)
    def write(self, entries): open(self.f, 'w').write(''.join(json.dumps(x, ensure_ascii=False) + '\n' for x in entries))

    def everything(self):
        out = []
        for db in ('episodes.db', 'decisions.db'):
            con = sqlite3.connect(self.pc.p(db))
            for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE '%fts%'"):
                out += [json.dumps(r, ensure_ascii=False) for r in con.execute(f'SELECT * FROM {t}')]
        return '\n'.join(out)

    def test_old_store_is_remasked_and_not_rewound(self):
        self.assertIn('2 fake', self.everything())                                 # what the older rules left
        ES.connect(self.pc.p('episodes.db')).close(); DS.connect(self.pc.p('decisions.db')).close()      # upgrade
        self.assertNotIn('2 fake', self.everything()); self.assertNotIn('hunter', self.everything())
        e = sqlite3.connect(self.pc.p('episodes.db'))
        summ = e.execute('SELECT summary FROM episodes').fetchone()[0]
        self.assertTrue(summ.startswith('비밀번호 [MASKED]') and summ.endswith('로 접속') and 'fake' not in summ, summ)   # LLM summary kept
        self.assertEqual(e.execute("SELECT count(*) FROM episodes_fts WHERE episodes_fts MATCH 'fake'").fetchone()[0], 0)
        d = sqlite3.connect(self.pc.p('decisions.db'))
        self.assertEqual(d.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'fake'").fetchone()[0], 0)
        self.assertEqual(d.execute("SELECT count(*) FROM decisions_fts WHERE decisions_fts MATCH 'fake'").fetchone()[0], 0)
        self.write(self.head + [pi_msg('e2', 'a1', 'user', '좋아 진행해', '2026-03-08T09:01:00Z')])       # one more turn
        _, R = P.update(self.cfg, ['ingest'], log=QUIET)
        self.assertNotIn('rewound', R['todoapp']['ingest']); self.assertEqual(R['todoapp']['ingest']['messages_added'], 1)
        d = sqlite3.connect(self.pc.p('decisions.db'))
        self.assertEqual(d.execute("SELECT status FROM decisions WHERE decision_id='D-001'").fetchone()[0], 'active')

    def test_upgrade_without_reopening_still_no_rewind(self):
        """the transcript grew before any connect() re-masked the store: ingest itself tells masking from a change"""
        for db in ('episodes.db', 'decisions.db'):
            c = sqlite3.connect(self.pc.p(db)); c.execute("UPDATE meta SET value=? WHERE key='mask_version'", (str(MASK_VERSION),)); c.commit(); c.close()
        self.write(self.head + [pi_msg('e2', 'a1', 'user', '좋아 진행해', '2026-03-08T09:01:00Z')])
        _, R = P.update(self.cfg, ['ingest'], log=QUIET)
        self.assertNotIn('rewound', R['todoapp']['ingest'])
        d = sqlite3.connect(self.pc.p('decisions.db'))
        self.assertEqual(d.execute("SELECT status FROM decisions WHERE decision_id='D-001'").fetchone()[0], 'active')
        self.assertNotIn('2 fake', '\n'.join(c for (c,) in d.execute('SELECT content FROM messages')))
        self.assertNotIn('2 fake', d.execute("SELECT decision FROM decisions").fetchone()[0])

def fake_store(cfg, d, projects):
    """a store folder written by older versions, holding sessions of the given projects (one episode each)"""
    os.makedirs(cfg.root(d), exist_ok=True)
    dc = DS.connect(cfg.root(d, 'decisions.db')); ec = ES.connect(cfg.root(d, 'episodes.db'))
    for i, p in enumerate(projects):
        sid = f's{i}-{d}'
        dc.execute('INSERT INTO sessions(session_id, project, raw_path, raw_hash, n_messages) VALUES (?,?,?,?,1)', (sid, p, f'/x/{sid}.jsonl', 'h'))
        dc.execute("INSERT INTO messages(session_id,seq,role,ts,content) VALUES (?,0,'user',NULL,?)", (sid, f'{p} 요청'))
        dc.execute("INSERT INTO decisions(decision_id,session_id,decision,msg_seq,status,scope) VALUES (?,?,?,0,'active',?)", (f'D-{d}-{i}', sid, f'{p} 결정', p))
        ec.execute('INSERT INTO sessions(session_id, agent, repo_id) VALUES (?,?,?)', (sid, 'pi', p))
        ec.execute('INSERT INTO episodes(episode_id, session_id, n, repo_id, request, final_reply, body) VALUES (?,?,1,?,?,?,?)',
                   (f'{sid}#1', sid, p, f'{p} 요청', '', json.dumps({'messages': {'L1': {}}})))
        ec.execute('INSERT INTO episodes_fts VALUES (?,?,?,?,?,?)', (f'{sid}#1', f'{p} 요청', '', '', '', ''))
    dc.commit(); ec.commit(); dc.close(); ec.close()

def held(pc):
    con = sqlite3.connect(pc.p('episodes.db'))
    return sorted(r for (r,) in con.execute('SELECT DISTINCT repo_id FROM sessions'))

class Folders(unittest.TestCase):
    def setUp(self): self.tmp = tempfile.mkdtemp(); self.cfg = load(self.tmp)
    def tearDown(self): shutil.rmtree(self.tmp)

    def test_one_to_one_even_ignoring_case(self):
        self.assertEqual(C.folder('owner/repo'), 'owner__repo'); self.assertEqual(C.folder('todoapp'), 'todoapp')
        names = ['owner/repo', 'owner__repo', 'a b', 'a_b', 'a/_b', 'a_/b', '.x', 'x', 'unknown', 'Demo', 'demo', 'DEMO', '프로젝트']
        self.assertEqual(len({C.folder(n).lower() for n in names}), len(names))
        self.assertEqual(C.folder(None), C.folder('unknown'))

    def test_case_only_names_get_separate_stores(self):
        """macOS: Demo and demo used to be one physical folder"""
        self.assertNotEqual(C.folder('Demo').lower(), C.folder('demo').lower())
        for n in ('Demo', 'demo'): os.makedirs(self.cfg.for_project(n).p())
        self.assertFalse(os.path.samefile(self.cfg.for_project('Demo').p(), self.cfg.for_project('demo').p()))

    def test_mixed_store_is_hidden_then_split(self):
        fake_store(self.cfg, 'owner__repo', ['owner/repo', 'owner__repo'])           # both names wrote here before the fix
        self.assertEqual(self.cfg.stores(), {})                                         # not served: results would mix
        logs = []; self.assertEqual(self.cfg.migrate_folders(logs.append), ['owner__repo'])
        st = self.cfg.stores()
        self.assertEqual(sorted(st), ['owner/repo', 'owner__repo'])
        self.assertEqual(held(st['owner/repo']), ['owner/repo']); self.assertEqual(held(st['owner__repo']), ['owner__repo'])
        self.assertEqual(st['owner__repo'].p(), self.cfg.root(C.folder('owner__repo')))
        self.assertEqual(len(os.listdir(self.cfg.root('_mixed'))), 1)                  # the original is kept

    def test_single_project_folder_is_served_then_moved(self):
        fake_store(self.cfg, 'Demo', ['Demo'])                                          # legacy folder name
        self.assertEqual(self.cfg.stores()['Demo'].p(), self.cfg.root('Demo'))         # served from where it is
        self.cfg.migrate_folders(QUIET)
        self.assertEqual(self.cfg.stores()['Demo'].p(), self.cfg.root(C.folder('Demo')))

    def test_mixed_store_not_served_over_rest(self):
        P.update(self.cfg, ['ingest', 'episodes'], log=QUIET)
        fake_store(self.cfg, 'owner__repo', ['owner/repo', 'owner__repo'])           # upgraded, no update since
        SV.setup(self.cfg, llm_on=False, dense_on=False, log=False)
        self.assertEqual(sorted(SV.STORES), ['team/notes', 'todoapp'])
        with self.assertRaises(SV.ApiError) as e: SV.search({'query': '요청', 'scope': 'owner/repo', 'category_mode': 'ignore'})
        self.assertIn('unknown scope', e.exception.msg)                                 # nothing from the mixed store

class ServerRefresh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.cfg = load(self.tmp)
        P.update(self.cfg, ['ingest', 'episodes'], log=QUIET)
        SV.setup(self.cfg, llm_on=False, dense_on=False, log=False)
    def tearDown(self): shutil.rmtree(self.tmp)

    def test_new_changed_and_removed_stores(self):
        self.assertEqual(sorted(SV.STORES), ['team/notes', 'todoapp'])
        fake_store(self.cfg, 'later', ['later'])                                       # an update made a new project
        self.assertEqual(SV.select('later'), 'later')                               # unknown scope: refreshed at once
        old = SV.STORES['todoapp']
        os.utime(self.cfg.for_project('todoapp').p('episodes.db'), ns=(time.time_ns() + 10**9,) * 2)
        SV.refresh(force=True); self.assertIsNot(SV.STORES['todoapp'], old)        # reopened (dense indexes re-synced)
        shutil.rmtree(self.cfg.root('later')); SV.refresh(force=True)
        self.assertNotIn('later', SV.STORES)

    def test_concurrent_lookup_and_refresh(self):
        """one request walks the stores looking for a session while another registers new projects"""
        import threading
        errors = []; sid = sqlite3.connect(self.cfg.for_project('todoapp').p('episodes.db')).execute('SELECT session_id FROM sessions').fetchone()[0]
        def lookups():
            for _ in range(150):
                try:
                    SV.locate(sid); SV.current()['db']
                    try: SV.locate('no-such-session')
                    except SV.ApiError: pass
                except Exception as e: errors.append(repr(e))
        def churn():
            for i in range(30):
                try: fake_store(self.cfg, f'p{i}', [f'p{i}']); SV.refresh(force=True)
                except Exception as e: errors.append(repr(e))
        ts = [threading.Thread(target=lookups) for _ in range(3)] + [threading.Thread(target=churn)]
        for t in ts: t.start()
        for t in ts: t.join()
        self.assertEqual(errors, [])

STUB_TORCH = """import pickle
class T(list):
    def half(self): return self
    def float(self): return self
    def cpu(self): return self
def stack(xs): return T(xs)
def zeros(*a): return T()
def save(obj, path):
    with open(path, 'wb') as f: pickle.dump(obj, f)
def load(path):
    with open(path, 'rb') as f: return pickle.load(f)
"""
CHILD = """import sys
from agentmem import dense as D
import torch
class Enc:
    def encode(self, texts, **k): return torch.T([[float(len(t))] for t in texts])
D.encoder = lambda: Enc()
cache, name = sys.argv[1], sys.argv[2]
for i in range(40):
    D.Index(cache, name).sync([(f'{name}-{j}', f'text {i} {j}') for j in range(3)], log=lambda *a: None)
"""

class DenseCacheBetweenProcesses(unittest.TestCase):
    """the server and an update save the same dense.pt (episodes and decisions entries)"""
    def test_two_processes_save_one_cache(self):
        import subprocess, sys
        tmp = tempfile.mkdtemp()
        try:
            stub = os.path.join(tmp, 'stub'); os.makedirs(stub); open(os.path.join(stub, 'torch.py'), 'w').write(STUB_TORCH)
            child = os.path.join(tmp, 'child.py'); open(child, 'w').write(CHILD)
            repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); cache = os.path.join(tmp, 'dense.pt')
            env = dict(os.environ, PYTHONPATH=os.pathsep.join([stub, repo]))
            ps = [subprocess.Popen([sys.executable, child, cache, n], env=env, stderr=subprocess.PIPE) for n in ('episodes', 'decisions', 'episodes')]
            outs = [(p.wait(), p.stderr.read().decode()) for p in ps]
            self.assertEqual([o[0] for o in outs], [0, 0, 0], outs)
            got = subprocess.run([sys.executable, '-c', 'import pickle, sys, torch; print(sorted(pickle.load(open(sys.argv[1], "rb"))))', cache],
                                 env=env, capture_output=True, text=True).stdout.strip()
            self.assertEqual(got, "['decisions', 'episodes']")                                # neither save lost the other
            self.assertEqual([f for f in os.listdir(tmp) if f.endswith('.tmp')], [])
        finally: shutil.rmtree(tmp)

class PlanAfterInterruptedExtract(unittest.TestCase):
    def test_plan_counts_pending_windows(self):
        tmp = tempfile.mkdtemp()
        try:
            cfg = load(tmp); P.update(cfg, ['ingest'], log=QUIET)                   # ingest done, extract never ran
            left = sum(len(build_windows(sqlite3.connect(pc.p('decisions.db')))) for pc in cfg.stores().values())
            self.assertGreater(left, 0)
            p = P.plan(cfg)
            self.assertEqual(p['new_or_changed'], 0); self.assertEqual(p['extract_windows_approx'], left)
        finally: shutil.rmtree(tmp)

if __name__ == '__main__': unittest.main()
