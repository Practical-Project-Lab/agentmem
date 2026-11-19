"""Fixes from the review of 2026-11-19: replies without JSON fail instead of looking empty, a stopped compete is
redone, replaced decisions leave conflicts, the API cost cap holds under concurrent calls. Offline."""
import json, os, shutil, tempfile, threading, time, unittest
from agentmem import config as C, transcripts as T, llm as L, answer as Q
from agentmem.decisions import store as DS, extract as EX, supersede as SU

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); p = os.path.join(self.tmp, 'agentmem.toml')
        open(p, 'w').write(f'[data]\ndir = "data"\nlayout = "single"\n[[sources]]\npath = "{FIX}/claude"\n[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n')
        self.cfg = C.load(p); L.configure(data_dir=self.cfg.root()); self.con = DS.connect(self.cfg.p('decisions.db'))
        self.saved = (L._cli, EX.llm, SU.llm)
    def tearDown(self):
        L._cli, EX.llm, SU.llm = self.saved; self.con.close(); shutil.rmtree(self.tmp)

class Replies(Base):
    def test_no_json_or_missing_key_is_an_error(self):
        L.CFG['backend'] = 'cli'
        for reply in ('결정이 없습니다.', '{"other": []}', '{"decisions": null}', '{"decisions": "없음"}', '{"decisions": [1]}',
                      '{"decisions": [{"quote": "q"}]}', '{"decisions": [{"decision": "d", "quote": "q"}]}'):   # no msg_seq
            L._cli = lambda p, m, t, r=reply: (r, 0.0, 1, None)
            with self.assertRaises(L.LLMError, msg=reply): L.llm('x', 'extract_s1', retries=2, keys={'decisions': [{'decision': str, 'quote': str, 'msg_seq': int}]})
        L._cli = lambda p, m, t: ('{"decisions": []}', 0.0, 1, None)
        self.assertEqual(L.llm('x', 'extract_s1', keys={'decisions': [{'decision': str, 'quote': str, 'msg_seq': int}]})[0], {'decisions': []})   # empty is fine

    def test_extract_watermark_stays(self):
        DS.ingest(self.con, self.cfg, T.find(self.cfg), log=lambda *a: None)
        before = dict(self.con.execute('SELECT session_id, extracted_upto FROM sessions'))
        L.CFG['backend'] = 'cli'; L._cli = lambda p, m, t: ('{"decisions": null}', 0.0, 1, None)
        EX.llm = L.llm
        with self.assertRaises(L.LLMError): EX.extract(self.con, 1, log=lambda *a: None)
        self.con.rollback()
        self.assertEqual(dict(self.con.execute('SELECT session_id, extracted_upto FROM sessions')), before)
        self.assertEqual(self.con.execute('SELECT count(*) FROM decisions').fetchone()[0], 0)

class Compete(Base):
    def add(self, did, text, step):
        self.con.execute("INSERT INTO decisions(decision_id,session_id,decision,decided_at,status,scope,step) VALUES (?,?,?,?,'active','todoapp',?)",
                         (did, 's', text, f'2026-03-0{did[-1]}T00:00:00Z', step))

    def test_stopped_compete_is_redone(self):
        self.add('D-001', '저장소는 SQLite', 2); self.add('D-002', '저장소는 Postgres', 2); self.con.commit()
        def fail(p, s, **k): raise L.LLMError('limit')
        SU.llm = fail
        with self.assertRaises(L.LLMError): SU.competing(self.con, 2)               # run 2 stops in compete
        calls = []
        SU.llm = lambda p, s, **k: (calls.append(p), ({'groups': [{'ids': ['D-001', 'D-002'], 'topic': '저장소', 'relation': 'conflict'}]}, 0.0))[1]
        st = SU.competing(self.con, 3)                                              # run 3: run 2's decisions still compared
        self.assertEqual((st['calls'], st['conflict_issues']), (1, 1))
        self.assertEqual(SU.competing(self.con, 4)['calls'], 0)                     # now they are done

    def test_upgrade_keeps_a_stopped_compete(self):          # a store from before compete_done, whose run 2 stopped in compete
        self.add('D-001', '저장소는 SQLite', 1); self.add('D-002', '저장소는 Postgres', 2)
        self.con.execute("INSERT INTO runs VALUES (1, 'a', 'b', ?)", (json.dumps({'extract': {}, 'compete': {}}),))
        self.con.execute("INSERT INTO runs VALUES (2, 'a', NULL, ?)", (json.dumps({'extract': {}}),)); self.con.commit()
        calls = []
        SU.llm = lambda p, s, **k: (calls.append(p), ({'groups': []}, 0.0))[1]
        SU.competing(self.con, 3)
        self.assertEqual(len(calls), 1); self.assertIn('D-002', calls[0])                # run 2's decision is compared
        self.assertEqual({d for (d,) in self.con.execute('SELECT decision_id FROM compete_done')}, {'D-001', 'D-002'})

    def test_confirm_keeps_unanswered_pairs(self):          # re-review: pairs: [] recorded every pair as rejected
        self.add('D-001', '저장소는 SQLite', 1); self.add('D-002', '저장소는 Postgres', 2); self.add('D-003', '테스트는 pytest', 3)
        self.con.execute("UPDATE decisions SET status='pending' WHERE decision_id IN ('D-002','D-003')")
        self.con.execute("INSERT INTO links VALUES ('decision','D-002','decision','D-001','supersedes','extractor','pending',NULL)")
        self.con.execute("INSERT INTO links VALUES ('decision','D-003','decision','D-001','supersedes','extractor','pending',NULL)"); self.con.commit()
        SU.llm = lambda p, s, **k: ({'pairs': [{'new': 'D-003', 'old': 'D-001', 'supersedes': False}]}, 0.0)   # D-002 pair skipped
        st = SU.confirm(self.con, 4)
        self.assertEqual((st['unanswered'], st['rejected_llm']), (1, 1))
        links = dict(((a, b), s) for a, b, s in self.con.execute("SELECT from_id, to_id, status FROM links"))
        self.assertEqual(links, {('D-002', 'D-001'): 'pending', ('D-003', 'D-001'): 'rejected'})
        self.assertEqual(dict(self.con.execute("SELECT decision_id, status FROM decisions WHERE decision_id IN ('D-002','D-003')")),
                         {'D-002': 'pending', 'D-003': 'active'})
        SU.llm = lambda p, s, **k: ({'pairs': [{'new': 'D-002', 'old': 'D-001', 'supersedes': True}]}, 0.0)
        self.assertEqual(SU.confirm(self.con, 5)['confirmed'], 1)                       # asked again, then settled

    def test_replaced_decision_leaves_conflicts(self):
        for i, t in enumerate(('A', 'B', 'C'), 1): self.add(f'D-00{i}', t, 1)
        self.con.execute("INSERT INTO issues(kind,target,detail,created_at,state) VALUES ('competing_actives','D-001,D-002,D-003','{\"topic\":\"t\"}','x','open')")
        self.con.execute("UPDATE decisions SET status='superseded', superseded_by='D-002' WHERE decision_id='D-003'"); self.con.commit()
        self.assertEqual([c['with'] for c in Q.conflicts(self.con, 'D-001')], ['D-002'])

class ApiCap(unittest.TestCase):
    def test_concurrent_calls_respect_the_cap(self):
        tmp = tempfile.mkdtemp(); saved = L._api_call
        try:
            L.configure(backend='api', data_dir=tmp, api_cap=1.0, budget=100.0)
            L.CFG['ledger'] = os.path.join(tmp, 'api_ledger.jsonl')          # another test may have left its own ledger path
            est = L.estimate('x' * 3000, L.CFG['model']); L.CFG['api_cap'] = est * 1.5    # room for one call, not two
            from types import SimpleNamespace as NS                                          # the reservation covers the worst reply
            worst = L.cost_of(L.CFG['model'], NS(input_tokens=1500, output_tokens=int(L.CFG['max_tokens'])))
            self.assertGreaterEqual(est, worst)
            def slow(prompt, model, timeout):
                time.sleep(0.3)
                with open(L._ledger(), 'a') as f: f.write(json.dumps({'t': 'x', 'model': model, 'cost': est, 'key': 't'}) + '\n')
                return '{"ok": true}', est, 300, None
            L._api_call = slow; res = []
            def go():
                try: res.append(L.llm('x' * 3000, 'test')[0])
                except L.BudgetExceeded: res.append('cap')
                except Exception as e: res.append(f'{type(e).__name__}: {e}')
            ts = [threading.Thread(target=go) for _ in range(2)]
            for t in ts: t.start()
            for t in ts: t.join()
            self.assertEqual(sorted(map(str, res)), sorted(['cap', str({'ok': True})]))
            self.assertLessEqual(L.api_spent(), L.CFG['api_cap'])
        finally: L._api_call = saved; L.configure(backend='cli'); shutil.rmtree(tmp)

if __name__ == '__main__':
    unittest.main()
