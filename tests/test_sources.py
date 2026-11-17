"""Transcript sources: new / appended conversations keep flowing into the stores; omp header cwd (rag_db #13);
<teammate-message> is not a user request (rag_db #12); pi sessions (rag_db #7). Offline, no LLM."""
import json, os, shutil, sqlite3, tempfile, unittest
from agentmem import config as C, pipeline as P, episodes as EP, transcripts as T, llm as L

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
PI = os.path.join(FIX, 'pi', '2026-03-07T09-00-00_dddddddd-0000-4000-8000-000000000004.jsonl')
NO_LLM = ['ingest', 'episodes', 'files']

def line(role, text, **kw):
    return json.dumps({'type': role, 'sessionId': kw.pop('sid'), 'uuid': kw.pop('uuid'), 'timestamp': kw.pop('ts'), 'cwd': '/work/todoapp',
                       'message': {'role': role, 'content': text if role == 'user' else [{'type': 'text', 'text': text}]}, **kw},
                      ensure_ascii=False) + '\n'

class Incremental(unittest.TestCase):
    """the same update run again picks up new transcripts and new turns appended to old ones"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.src = os.path.join(self.tmp, 'src'); os.makedirs(self.src)
        shutil.copy(os.path.join(FIX, 'claude', 'aaaaaaaa-0000-4000-8000-000000000001.jsonl'), self.src)
        p = os.path.join(self.tmp, 'agentmem.toml')
        open(p, 'w').write(f'[data]\ndir = "data"\n[[sources]]\npath = "{self.src}"\n[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n'
                           '[episodes]\nsummaries = false\n[dense]\nenabled = false\n')
        self.cfg = C.load(p); L.configure(data_dir=self.cfg['data']['dir'])
    def tearDown(self): shutil.rmtree(self.tmp)

    def counts(self):
        pc = self.cfg.for_project('todoapp')                                                          # data/todoapp/
        e = sqlite3.connect(pc.p('episodes.db')); d = sqlite3.connect(pc.p('decisions.db'))
        return (e.execute('SELECT count(*) FROM sessions').fetchone()[0], e.execute('SELECT count(*) FROM episodes').fetchone()[0],
                d.execute('SELECT count(*) FROM messages').fetchone()[0])

    def test_new_and_appended_conversations(self):
        P.update(self.cfg, NO_LLM, log=lambda *a: None); s0, e0, m0 = self.counts()
        self.assertEqual(s0, 1)
        self.assertEqual(P.plan(self.cfg)['new_or_changed'], 0)                                   # nothing new: no work
        # a new conversation appears
        sid = 'eeeeeeee-0000-4000-8000-000000000005'
        open(os.path.join(self.src, f'{sid}.jsonl'), 'w').write(
            line('user', '로그 레벨을 환경 변수로 바꾸자.', sid=sid, uuid='u1', ts='2026-03-09T10:00:00Z') +
            line('assistant', 'LOG_LEVEL 환경 변수로 읽게 바꿨습니다.', sid=sid, uuid='a1', ts='2026-03-09T10:01:00Z'))
        self.assertEqual(P.plan(self.cfg)['new_or_changed'], 1)
        P.update(self.cfg, NO_LLM, log=lambda *a: None); s1, e1, m1 = self.counts()
        self.assertEqual((s1, e1), (2, e0 + 1)); self.assertGreater(m1, m0)
        # the same conversation continues (lines appended)
        with open(os.path.join(self.src, f'{sid}.jsonl'), 'a') as f:
            f.write(line('user', '기본값은 INFO로 해줘.', sid=sid, uuid='u2', ts='2026-03-09T11:00:00Z'))
            f.write(line('assistant', '기본값을 INFO로 했습니다.', sid=sid, uuid='a2', ts='2026-03-09T11:01:00Z'))
        self.assertEqual(P.plan(self.cfg)['new_or_changed'], 1)
        P.update(self.cfg, NO_LLM, log=lambda *a: None); s2, e2, m2 = self.counts()
        self.assertEqual((s2, e2, m2), (2, e1 + 1, m1 + 2))                                         # no duplicates
        reqs = [r for (r,) in sqlite3.connect(self.cfg.for_project('todoapp').p('episodes.db')).execute('SELECT request FROM episodes WHERE session_id=? ORDER BY n', (sid,))]
        self.assertEqual(reqs, ['로그 레벨을 환경 변수로 바꾸자.', '기본값은 INFO로 해줘.'])

class Parsers(unittest.TestCase):
    def test_omp_header_cwd(self):                                                                  # rag_db #13
        f = os.path.join(tempfile.mkdtemp(), '2026-03-05_ffffffff-0000-4000-8000-000000000006.jsonl')
        open(f, 'w').write(''.join(json.dumps(x, ensure_ascii=False) + '\n' for x in [
            {'type': 'session', 'id': 'ffffffff-0000-4000-8000-000000000006', 'timestamp': '2026-03-05T10:00:00Z', 'cwd': '/work/gir'},
            {'type': 'message', 'id': 'm1', 'timestamp': '2026-03-05T10:00:05Z', 'message': {'role': 'user', 'content': [{'type': 'text', 'text': '빌드 고쳐줘'}]}},
            {'type': 'message', 'id': 'm2', 'timestamp': '2026-03-05T10:00:09Z', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': '고쳤습니다.'}]}}]))
        eps = EP.build(f)
        self.assertEqual([e['project']['path'] for e in eps], ['/work/gir'])
        shutil.rmtree(os.path.dirname(f))

    def test_teammate_message_is_not_a_request(self):                                               # rag_db #12
        self.assertTrue('<teammate-message from="reviewer">LGTM</teammate-message>'.startswith(EP.SYNTHETIC_PREFIXES))

    def test_pi_session(self):                                                                      # rag_db #7
        self.assertEqual(EP.detect_format(PI), 'pi')
        out = EP.build(PI, with_session=True); s, eps = out['session'], out['episodes']
        self.assertEqual((s['agent'], s['session_id']), ('pi', 'dddddddd-0000-4000-8000-000000000004'))
        self.assertEqual(len(eps), 1)                                         # abandoned branch, bashExecution, custom: not requests
        e = eps[0]
        self.assertTrue(e['messages']['L1']['request'].startswith('노트 저장 형식을 JSON에서 SQLite로'))
        self.assertEqual(e['project']['path'], '/work/notes')
        self.assertIn('SQLite 저장으로 바꿨습니다', e['messages']['L1']['final_reply'])
        self.assertNotIn('YAML', json.dumps(e, ensure_ascii=False))
        self.assertEqual([m['model'] for m in s['model_changes']], ['anthropic/claude-sonnet-5-5', 'anthropic/claude-opus-5-5'])
        self.assertEqual([m['file'] for m in e['modifications']], ['/work/notes/store.py'])
        t = T.read(PI)                                                         # decision-store reader: same branch
        self.assertEqual(t['cwd'], '/work/notes')
        self.assertFalse(any('YAML' in m[1] for m in t['messages']))

if __name__ == '__main__':
    unittest.main()
