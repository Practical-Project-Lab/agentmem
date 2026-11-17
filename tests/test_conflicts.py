"""Decision objects carry their open conflicts (competing_actives issues), offline."""
import shutil, sqlite3, tempfile, unittest
from agentmem import answer as Q, server as SV
from test_mcp import build, B

class Conflicts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); cls.path, cls.cfg = build(cls.tmp)
        con = sqlite3.connect(cls.cfg.for_project('todoapp').p('decisions.db'))
        for did, text in (('D-002', '저장소는 SQLite를 유지한다.'), ('D-0010', '저장소는 MySQL로 한다.')):
            con.execute("""INSERT INTO decisions(decision_id,session_id,decision,quote,msg_seq,decided_at,status,scope,step)
                           VALUES (?,?,?,?,0,'2026-03-11T00:00:00Z','active','todoapp',1)""", (did, B, text, text))
        con.executemany("INSERT INTO issues(kind,target,detail,created_at,state) VALUES ('competing_actives',?,?,?,?)",
                        [('D-001,D-002', '{"topic": "저장소 DB"}', '2026-03-12T00:00:00Z', 'open'),
                         ('D-0010,D-002', '{"topic": "다른 주제"}', '2026-03-12T00:00:00Z', 'open'),
                         ('D-001,D-0010', '{"topic": "정리됨"}', '2026-03-12T00:00:00Z', 'resolved_by_supersede')])
        con.commit(); cls.con = con
        SV.setup(cls.cfg, llm_on=True, dense_on=False, log=False)
    @classmethod
    def tearDownClass(cls): cls.con.close(); shutil.rmtree(cls.tmp)

    def test_open_only_exact_ids(self):
        self.assertEqual([(c['with'], c['topic']) for c in Q.conflicts(self.con, 'D-001')], [('D-002', '저장소 DB')])   # closed one left out
        self.assertEqual(sorted(c['with'] for c in Q.conflicts(self.con, 'D-002')), ['D-001', 'D-0010'])
        self.assertEqual(Q.conflicts(self.con, 'D-00'), [])                                                           # no prefix matches

    def test_in_answer(self):
        saved = Q.llm
        Q.llm = lambda prompt, step, **kw: ({'answers': [{'id': 'D-001', 'evidence': '저장소를 Postgres로 바꾼다'}]} if step == 'query_answer'
                                            else {'answers': True, 'partial': False}, 0.0)
        try: out = SV.answer({'query': '저장소는 무엇으로 하기로 했나?', 'scope': 'todoapp'})[1]
        finally: Q.llm = saved
        self.assertEqual(out['answer']['conflicts'][0]['with'], 'D-002')
        self.assertEqual(out['answer']['conflicts'][0]['topic'], '저장소 DB')

    def test_in_memory_file(self):                                       # spec_skill looks decisions up by work file
        from agentmem import mcp as M
        f = M.call_tool(self.cfg, 'memory_file', {'file': 'db.py'})
        d = {x['id']: x for x in (f.get('structuredContent') or f)['decisions']}
        self.assertEqual([(c['with'], c['topic']) for c in d['D-001']['conflicts']], [('D-002', '저장소 DB')])

if __name__ == '__main__':
    unittest.main()
