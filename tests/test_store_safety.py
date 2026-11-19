"""Review of ea18cc8: stores masked with older rules are re-masked, secret fields / flags are masked, project folders are
one-to-one, a running server sees stores an update made, and update --plan counts windows an interrupted extract left."""
import json, os, shutil, sqlite3, tempfile, time, unittest
from agentmem import config as C, pipeline as P, server as SV, llm as L, episode_store as ES
from agentmem.decisions import store as DS
from agentmem.decisions.extract import build_windows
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

class Remask(unittest.TestCase):
    """a store built with older rules keeps its rows (the transcript did not change); connect() masks them again"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.cfg = load(self.tmp)
        P.update(self.cfg, ['ingest', 'episodes'], log=QUIET)
        self.pc = self.cfg.for_project('todoapp')
    def tearDown(self): shutil.rmtree(self.tmp)

    def test_old_store_is_remasked(self):
        e = sqlite3.connect(self.pc.p('episodes.db'))
        eid = e.execute('SELECT episode_id FROM episodes LIMIT 1').fetchone()[0]
        e.execute("UPDATE episodes SET request='login --password hunter2-fake' WHERE episode_id=?", (eid,))
        e.execute("UPDATE episodes_fts SET request='login --password hunter2-fake' WHERE episode_id=?", (eid,))
        e.execute('INSERT INTO tool_calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                  (eid, 999, 1, None, 'Bash', 0, json.dumps({'password': 'hunter2-fake'}), 0, '[]', 0, 'ok --token abc', 0))
        e.execute("UPDATE meta SET value='1' WHERE key='mask_version'"); e.commit(); e.close()
        d = sqlite3.connect(self.pc.p('decisions.db'))
        mid = d.execute('SELECT id FROM messages LIMIT 1').fetchone()[0]
        d.execute("UPDATE messages SET content='DB_PASSWORD: hunter2-fake' WHERE id=?", (mid,))
        d.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
        d.execute("UPDATE meta SET value='1' WHERE key='mask_version'"); d.commit(); d.close()

        ES.connect(self.pc.p('episodes.db')).close(); DS.connect(self.pc.p('decisions.db')).close()
        e = sqlite3.connect(self.pc.p('episodes.db'))
        self.assertNotIn('hunter2', e.execute('SELECT request FROM episodes WHERE episode_id=?', (eid,)).fetchone()[0])
        self.assertEqual(e.execute("SELECT count(*) FROM episodes_fts WHERE episodes_fts MATCH 'hunter2'").fetchone()[0], 0)
        self.assertEqual(json.loads(e.execute('SELECT input FROM tool_calls WHERE idx=999').fetchone()[0]), {'password': '[MASKED]'})
        self.assertEqual(e.execute("SELECT value FROM meta WHERE key='mask_version'").fetchone()[0], str(MASK_VERSION))
        d = sqlite3.connect(self.pc.p('decisions.db'))
        self.assertEqual(d.execute('SELECT content FROM messages WHERE id=?', (mid,)).fetchone()[0], 'DB_PASSWORD: [MASKED]')
        self.assertEqual(d.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'hunter2'").fetchone()[0], 0)

    def test_remasked_messages_do_not_rewind(self):
        d = sqlite3.connect(self.pc.p('decisions.db')); d.execute("UPDATE meta SET value='1' WHERE key='mask_version'"); d.commit(); d.close()
        DS.connect(self.pc.p('decisions.db')).close()
        d = sqlite3.connect(self.pc.p('decisions.db')); d.execute('UPDATE sessions SET raw_hash=NULL'); d.commit(); d.close()
        _, R = P.update(self.cfg, ['ingest'], log=QUIET)
        self.assertNotIn('rewound', R['todoapp']['ingest'])

class Folders(unittest.TestCase):
    def test_one_to_one(self):
        self.assertEqual(C.folder('owner/repo'), 'owner__repo'); self.assertEqual(C.folder('todoapp'), 'todoapp')
        names = ['owner/repo', 'owner__repo', 'a b', 'a_b', 'a/_b', 'a_/b', '.x', 'x', None, 'unknown']
        fs = {C.folder(n) for n in names if n}; self.assertEqual(len(fs), len([n for n in names if n]))
        self.assertEqual(C.folder(None), C.folder('unknown'))

    def test_migrate_and_shared(self):
        tmp = tempfile.mkdtemp()
        try:
            cfg = load(tmp, CONF + '[[projects]]\nname = "a b"\nmatch = ["/work/ab"]\n[[projects]]\nname = "x__y"\nmatch = ["/work/xy"]\n'
                       '[[projects]]\nname = "x/y"\nmatch = ["/work/x/y"]\n')
            for d in ('a_b', 'x__y'):
                os.makedirs(cfg.root(d)); sqlite3.connect(cfg.root(d, 'episodes.db')).close()
            logs = []; shared = cfg.migrate_folders(logs.append)
            self.assertTrue(os.path.exists(cfg.root(C.folder('a b'), 'episodes.db'))); self.assertFalse(os.path.exists(cfg.root('a_b')))
            self.assertEqual(shared, ['x__y'])                     # x__y and x/y both used it: left alone, reported
            self.assertIn('a b', cfg.stores()); self.assertIn('x/y', cfg.stores())
        finally: shutil.rmtree(tmp)

class ServerRefresh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.cfg = load(self.tmp)
        P.update(self.cfg, ['ingest', 'episodes'], log=QUIET)
        SV.setup(self.cfg, llm_on=False, dense_on=False, log=False)
    def tearDown(self): shutil.rmtree(self.tmp)

    def test_new_changed_and_removed_stores(self):
        self.assertEqual(sorted(SV.STORES), ['team/notes', 'todoapp'])
        shutil.copytree(self.cfg.root('todoapp'), self.cfg.root('later'))          # an update made a new project
        self.assertEqual(SV.select('later'), 'later')                               # unknown scope: refreshed at once
        old = SV.STORES['todoapp']
        e = sqlite3.connect(self.cfg.for_project('todoapp').p('episodes.db')); e.execute("UPDATE episodes SET category=category"); e.commit(); e.close()
        os.utime(self.cfg.for_project('todoapp').p('episodes.db'), ns=(time.time_ns() + 10**9,) * 2)
        SV.refresh(force=True); self.assertIsNot(SV.STORES['todoapp'], old)        # reopened (dense indexes re-synced)
        shutil.rmtree(self.cfg.root('later')); SV.refresh(force=True)
        self.assertNotIn('later', SV.STORES)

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
