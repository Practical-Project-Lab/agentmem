"""[episodes] summaries = "lazy": no LLM summaries at update; an episode's L1 summary + category is made when it is first
used (detail and document pack wait for it, search answers first and makes them behind), stored, and kept by re-ingest."""
import os, shutil, sqlite3, tempfile, threading, time, unittest
from unittest import mock
from agentmem import config as C, pipeline as P, server as SV, llm as L, episode_store as ES, episodes as EP

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
CONF = f'''
[data]
dir = "data"
[[sources]]
path = "{FIX}/claude"
glob = "**/*.jsonl"
[[projects]]
name = "todoapp"
match = ["/work/todoapp"]
[episodes]
summaries = "lazy"
[dense]
enabled = false
'''
QUIET = lambda *a: None
CALLS = []

def fake_llm(prompt, kind, keys=None, **kw):
    """the L1 prompt lists episodes as '## <id>'; answer each with a summary naming it"""
    import re
    ids = re.findall(r'^## (\S+)$', prompt, re.M); CALLS.append(ids)
    return {'items': [{'id': i, 'category': 'feature', 'summary': f'요약 {i}'} for i in ids]}, 0.0

class LazySummaries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); p = os.path.join(self.tmp, 'agentmem.toml'); open(p, 'w').write(CONF)
        self.cfg = C.load(p); L.configure(data_dir=self.cfg.root()); CALLS.clear()
        self.patch = mock.patch('agentmem.llm.llm', fake_llm); self.patch.start()
        P.update(self.cfg, ['ingest', 'episodes'], log=QUIET)
        self.db = self.cfg.for_project('todoapp').p('episodes.db')
        SV.setup(self.cfg, llm_on=True, dense_on=False, log=False)
    def tearDown(self): self.patch.stop(); shutil.rmtree(self.tmp)

    def q(self, sql, *a): return sqlite3.connect(self.db).execute(sql, a).fetchall()

    def test_update_makes_none(self):
        self.assertEqual(CALLS, [])
        self.assertEqual(self.q('SELECT count(*) FROM episodes WHERE summary IS NOT NULL')[0][0], 0)

    def test_detail_waits_and_keeps(self):
        eid = self.q('SELECT episode_id FROM episodes ORDER BY episode_id LIMIT 1')[0][0]
        _, e = SV.get_episode(eid, {})
        self.assertEqual(e['messages']['L1']['summary'], f'요약 {eid}'); self.assertEqual(e['category']['code'], 'feature')
        self.assertEqual(self.q('SELECT summary, category FROM episodes WHERE episode_id=?', eid)[0], (f'요약 {eid}', 'feature'))
        self.assertEqual(self.q("SELECT episode_id FROM episodes_fts WHERE episodes_fts MATCH '\"요약 \"'"), [(eid,)])   # searchable
        SV.get_episode(eid, {}); self.assertEqual(len(CALLS), 1)                     # stored: not made twice
        os.utime(self.cfg['sources'][0]['path'])
        with sqlite3.connect(self.db) as c: c.execute('DELETE FROM ingest_state')     # re-ingest every transcript
        P.update(self.cfg, ['episodes'], log=QUIET)
        self.assertEqual(self.q('SELECT summary FROM episodes WHERE episode_id=?', eid)[0][0], f'요약 {eid}')   # unchanged episode keeps it
        self.assertEqual(len(CALLS), 1)

    def test_search_answers_first(self):
        gate = threading.Event()
        def slow(*a, **k): gate.wait(5); return fake_llm(*a, **k)
        with mock.patch('agentmem.llm.llm', slow):
            _, out = SV.search({'query': 'todo', 'category_mode': 'ignore', 'limit': 3})
            ids = [h['episode']['episode_id'] for h in out['results']]
            self.assertTrue(ids)
            self.assertTrue(all(h['episode']['messages']['L1'].get('summary') is None for h in out['results']))
            self.assertIn('SUMMARY_PENDING', [w['code'] for w in out['warnings']])
            gate.set()
            for _ in range(100):
                if not ES.unsummarized(sqlite3.connect(self.db), ids): break
                time.sleep(0.05)
        self.assertEqual(ES.unsummarized(sqlite3.connect(self.db), ids), [])
        self.assertEqual(len(CALLS), 1); self.assertEqual(sorted(CALLS[0]), sorted(ids))   # one batched call

    def test_changed_episode_not_overwritten(self):
        eid = self.q('SELECT episode_id FROM episodes ORDER BY episode_id LIMIT 1')[0][0]
        def racing(*a, **k):                                         # an update rewrites the episode while the LLM runs
            with sqlite3.connect(self.db) as c: c.execute("UPDATE episodes SET final_reply='다른 답' WHERE episode_id=?", (eid,))
            return fake_llm(*a, **k)
        with mock.patch('agentmem.llm.llm', racing):
            self.assertEqual(ES.summarize(sqlite3.connect(self.db), [eid]), 0)
        self.assertIsNone(self.q('SELECT summary FROM episodes WHERE episode_id=?', eid)[0][0])

    def test_category_filter_keeps_unclassified(self):
        with mock.patch.object(SV, 'classify', lambda t: ({'code': 'bugfix', 'label': '버그 수정', 'alternatives': []}, 0.0)):
            _, out = SV.search({'query': 'todo', 'category_mode': 'filter', 'limit': 50, 'detail': ['L2']})
        self.assertTrue(out['results'])

    def test_off_without_llm(self):
        SV.setup(self.cfg, llm_on=False, dense_on=False, log=False)
        eid = self.q('SELECT episode_id FROM episodes LIMIT 1')[0][0]
        _, e = SV.get_episode(eid, {}); self.assertIsNone(e['messages']['L1'].get('summary')); self.assertEqual(CALLS, [])

    def test_config_values(self):
        p = os.path.join(self.tmp, 'bad.toml'); open(p, 'w').write('[episodes]\nsummaries = "sometimes"\n')
        with self.assertRaises(ValueError): C.load(p)
        open(p, 'w').write(''); self.assertEqual(C.load(p)['episodes']['summaries'], 'lazy')

if __name__ == '__main__': unittest.main()
