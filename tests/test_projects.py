"""One data folder per project: routing, per-project update, a server over several stores, split of a single-folder store."""
import json, os, shutil, sqlite3, tempfile, unittest
from agentmem import config as C, pipeline as P, server as SV, llm as L

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
CONF = f'''
[data]
dir = "data"
layout = "{{layout}}"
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
NO_LLM = ['ingest', 'episodes', 'files']

def load(tmp, layout):
    p = os.path.join(tmp, 'agentmem.toml'); open(p, 'w').write(CONF.replace('{layout}', layout))
    cfg = C.load(p); L.configure(data_dir=cfg.root()); return cfg

class PerProject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); cls.cfg = load(cls.tmp, 'per_project')
        cls.steps, cls.R = P.update(cls.cfg, NO_LLM, log=lambda *a: None)
        SV.setup(cls.cfg, llm_on=False, dense_on=False, log=False)
    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp)

    def test_folders_and_routes(self):
        root = self.cfg.root()
        self.assertTrue(os.path.exists(os.path.join(root, 'todoapp', 'decisions.db')))
        self.assertTrue(os.path.exists(os.path.join(root, 'team__notes', 'episodes.db')))     # owner/repo -> owner__repo
        self.assertFalse(os.path.exists(os.path.join(root, 'decisions.db')))
        routes = json.load(open(os.path.join(root, 'routes.json')))
        self.assertEqual(sorted(routes.values()), ['team/notes', 'todoapp', 'todoapp'])
        self.assertEqual(sorted(self.cfg.stores()), ['team/notes', 'todoapp'])
        n = lambda name: sqlite3.connect(self.cfg.for_project(name).p('decisions.db')).execute('SELECT count(*), group_concat(DISTINCT project) FROM sessions').fetchone()
        self.assertEqual(n('todoapp'), (2, 'todoapp')); self.assertEqual(n('team/notes'), (1, 'team/notes'))
        st = P.status(self.cfg); self.assertEqual(st['sessions'], 3); self.assertEqual(set(st['projects']), {'todoapp', 'team/notes'})

    def test_rerun_is_noop(self):
        _, R = P.update(self.cfg, ['ingest'], log=lambda *a: None)
        self.assertEqual(R['todoapp']['ingest']['unchanged'], 2); self.assertEqual(R['team/notes']['ingest']['new'], 0)

    def test_server_picks_store(self):
        with self.assertRaises(SV.ApiError) as e: SV.search({'query': 'Postgres', 'category_mode': 'ignore'})
        self.assertIn('scope is required', e.exception.msg)
        r = SV.search({'query': 'Postgres 락 에러', 'scope': 'todoapp', 'category_mode': 'ignore'})[1]
        self.assertTrue(r['results'] and all(h['episode']['project']['repo_id'] == 'todoapp' for h in r['results']))
        with self.assertRaises(SV.ApiError): SV.search({'query': 'x', 'scope': 'nope', 'category_mode': 'ignore'})
        eid = sqlite3.connect(self.cfg.for_project('team/notes').p('episodes.db')).execute('SELECT episode_id FROM episodes LIMIT 1').fetchone()[0]
        self.assertEqual(SV.get_episode(eid, {})[1]['episode_id'], eid)                                      # found by session id

class Split(unittest.TestCase):
    def test_split_single_store(self):
        tmp = tempfile.mkdtemp()
        try:
            single = load(tmp, 'single'); P.update(single, NO_LLM, log=lambda *a: None)
            con = sqlite3.connect(single.p('decisions.db'))
            sid = dict(con.execute('SELECT project, session_id FROM sessions'))
            for did, scope in (('D-001', 'todoapp'), ('D-002', 'todoapp'), ('D-003', 'team/notes')):
                con.execute("INSERT INTO decisions(decision_id,session_id,decision,scope,status) VALUES (?,?,?,?, 'active')", (did, sid[scope], did, scope))
            con.execute("INSERT INTO links VALUES ('decision','D-002','decision','D-001','supersedes','t','confirmed',NULL)")
            con.execute("INSERT INTO links VALUES ('decision','D-003','decision','D-001','supersedes','t','confirmed',NULL)")   # across projects
            con.execute("INSERT INTO issues(kind,target,detail,state) VALUES ('competing_actives','D-001,D-003','{}','open')")
            from agentmem import docs as DOCS, code as CODE, github as GH
            DOCS.ensure(con); CODE.ensure(con); GH.ensure(con)                       # repository caches of the other project
            con.execute("INSERT INTO doc_sections VALUES ('beta.md#0','beta.md',0,'beta','beta 비밀 문서','h')")
            con.execute("INSERT INTO doc_fts VALUES ('beta.md#0','beta','beta 비밀 문서')")
            con.execute("INSERT INTO decision_docs VALUES ('D-003','beta.md#0','h','agrees','n','t')")
            con.execute("INSERT INTO decision_code VALUES ('D-003','f','t','[]',NULL,'yes','h','t',NULL)")
            con.execute("CREATE TABLE later_table (decision_id TEXT, x TEXT)")                # any table added later
            con.executemany("INSERT INTO later_table VALUES (?, 'x')", [('D-001',), ('D-003',)])
            con.commit(); con.close()
            cfg = load(tmp, 'per_project')
            self.assertTrue(cfg.legacy_single())
            with self.assertRaises(SystemExit): P.update(cfg, NO_LLM, log=lambda *a: None)
            out = P.split(cfg, log=lambda *a: None)
            self.assertEqual({k: v['decisions'] for k, v in out['projects'].items()}, {'todoapp': 2, 'team/notes': 1})
            self.assertFalse(cfg.legacy_single()); self.assertTrue(os.path.exists(os.path.join(out['backup'], 'decisions.db')))
            t = sqlite3.connect(cfg.for_project('todoapp').p('decisions.db'))
            self.assertEqual(t.execute('SELECT from_id, to_id FROM links').fetchall(), [('D-002', 'D-001')])   # cross-project link dropped
            self.assertEqual(t.execute('SELECT count(*) FROM issues').fetchone()[0], 0)
            names = {n for (n,) in t.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertFalse(names & {'doc_sections', 'doc_fts', 'decision_docs', 'decision_code'})        # caches rebuilt per project
            self.assertEqual(t.execute('SELECT decision_id FROM later_table').fetchall(), [('D-001',)])
            self.assertNotIn(b'beta \xeb\xb9\x84\xeb\xb0\x80', open(cfg.for_project('todoapp').p('decisions.db'), 'rb').read())   # not even in free pages
            self.assertEqual(t.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'Postgres'").fetchone()[0] > 0, True)
            e = sqlite3.connect(cfg.for_project('team/notes').p('episodes.db'))
            self.assertEqual({r[0] for r in e.execute('SELECT DISTINCT repo_id FROM episodes')}, {'team/notes'})
            _, R = P.update(cfg, ['ingest'], log=lambda *a: None)                      # routes.json written by split: nothing new
            self.assertEqual(R['todoapp']['ingest']['unchanged'], 2)
        finally: shutil.rmtree(tmp)

if __name__ == '__main__':
    unittest.main()
