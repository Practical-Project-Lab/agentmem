"""Codex CLI rollouts (~/.codex/sessions): generation 1 (exec_command / apply_patch / user_message events) and 3
(item_completed items), Codex's own subagent sessions skipped, both stores fed. Synthetic fixtures, offline."""
import os, shutil, sqlite3, tempfile, unittest
from agentmem import config as C, episodes as EP, transcripts as T, pipeline as P, llm as L

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'codex')
D = os.path.join(FIX, '2026', '03', '12')
G1 = os.path.join(D, 'rollout-2026-03-12T09-00-00-01aaaaaa-0000-7000-8000-000000000001.jsonl')
G3 = os.path.join(D, 'rollout-2026-03-12T10-00-00-01bbbbbb-0000-7000-8000-000000000002.jsonl')
SUB = os.path.join(D, 'rollout-2026-03-12T10-05-00-01cccccc-0000-7000-8000-000000000003.jsonl')

class Codex(unittest.TestCase):
    def test_generation_1(self):
        self.assertEqual(EP.detect_format(G1), 'codex')
        out = EP.build(G1, with_session=True); s, eps = out['session'], out['episodes']
        self.assertEqual((s['agent'], s['session_id']), ('codex', '01aaaaaa-0000-7000-8000-000000000001'))
        self.assertEqual([e['messages']['L1']['request'] for e in eps],                       # AGENTS.md / environment are not requests
                         ['할 일 마감일 정렬을 추가하자. 마감일 없는 건 맨 뒤로.', '실패한 테스트는 고치지 말고 건너뛰어.'])   # the resend is one request
        e = eps[0]
        self.assertEqual(e['project']['path'], '/work/todoapp')
        self.assertNotIn('oai-mem-citation', e['messages']['L1']['final_reply'])
        self.assertEqual([(m['kind'], m['file'], m['outcome']) for m in e['modifications'] if m['kind'] != 'check'], [('edit', '/work/todoapp/app/todo.py', 'applied')])
        self.assertEqual([(m['command'], m['outcome']) for m in e['modifications'] if m['kind'] == 'check'], [('pytest -q', 'failed')])
        self.assertIn('+    return sorted(items', e['messages']['L2'][0]['diff'])
        l3 = e['messages']['L3']['items']
        self.assertEqual([x['tool'] for x in l3], ['exec_command', 'apply_patch', 'exec_command']); self.assertTrue(l3[2]['result']['is_error'])
        mod_seq = next(m['seq'] for m in e['modifications'] if m['kind'] == 'edit')
        self.assertEqual(next(x for x in l3 if x['seq'] == mod_seq)['input']['patch'][:15], '*** Begin Patch')   # edit <-> its call (repo checks)
        self.assertEqual([m['model'] for m in s['model_changes']], ['gpt-5.4', 'gpt-5.5'])
        self.assertEqual(len(s['compactions']), 1)

    def test_generation_3(self):
        out = EP.build(G3, with_session=True); e = out['episodes'][0]
        self.assertEqual(e['messages']['L1']['request'], '노트 검색을 대소문자 무시로 바꿔줘')
        self.assertEqual([(m['kind'], m.get('file') or m.get('command'), m['outcome']) for m in e['modifications']],
                         [('edit', '/work/notes/notes.py', 'applied'), ('check', 'pytest -q', 'passed')])
        self.assertIn('q.lower()', e['messages']['L2'][0]['diff'])
        self.assertIn('exec_command', [x['tool'] for x in e['messages']['L3']['items']])
        self.assertEqual(out['session']['model_changes'][0]['model'], 'gpt-6'); self.assertEqual(len(out['session']['compactions']), 1)

    def test_subagent_session_skipped(self):
        self.assertEqual(EP.build(SUB), []); self.assertEqual(T.read(SUB)['messages'], [])

    def test_decision_messages(self):
        t = T.read(G1)
        self.assertEqual((t['format'], t['session_id'], t['cwd']), ('codex', '01aaaaaa-0000-7000-8000-000000000001', '/work/todoapp'))
        self.assertEqual([r for r, _, _ in t['messages']], ['user', 'assistant', 'user', 'assistant'])   # the resend is recorded once
        self.assertFalse(any('AGENTS.md' in x or 'environment_context' in x or 'oai-mem' in x for _, _, x in t['messages']))

    def test_pipeline_routes_by_cwd(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, 'agentmem.toml')
            open(p, 'w').write(f'[data]\ndir = "data"\n[[sources]]\npath = "{FIX}"\nglob = "**/rollout-*.jsonl"\n'
                               '[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n[[projects]]\nname = "notes"\nmatch = ["/work/notes"]\n'
                               '[episodes]\nsummaries = false\n[dense]\nenabled = false\n')
            cfg = C.load(p); L.configure(data_dir=cfg.root())
            P.update(cfg, ['ingest', 'episodes', 'files'], log=lambda *a: None)
            self.assertEqual(sorted(cfg.stores()), ['notes', 'todoapp'])
            e = sqlite3.connect(cfg.for_project('notes').p('episodes.db'))
            self.assertEqual(e.execute('SELECT count(*), group_concat(DISTINCT agent) FROM episodes').fetchone(), (1, 'codex'))   # subagent left out
            d = sqlite3.connect(cfg.for_project('todoapp').p('decisions.db'))
            self.assertEqual(d.execute('SELECT count(*) FROM messages').fetchone()[0], 4)
        finally: shutil.rmtree(tmp)

if __name__ == '__main__':
    unittest.main()

# ------------------------------------------------------------------ review of #12 (f04d909)
import json
def _L(ts, type_, payload): return {'timestamp': ts, 'type': type_, 'payload': payload}
def _msg(role, text, kind='output_text', phase=None):
    return {'type': 'message', 'role': role, 'content': [{'type': kind, 'text': text}], **({'phase': phase} if phase else {})}
def _item(ts, item): return _L(ts, 'event_msg', {'type': 'item_completed', 'item': item})
SID = '01dddddd-0000-7000-8000-000000000004'
HEAD = [_L('2026-03-13T09:00:00Z', 'session_meta', {'id': SID, 'cwd': '/work/todoapp', 'source': 'cli'}),
        _L('2026-03-13T09:00:01Z', 'turn_context', {'turn_id': 't1', 'cwd': '/work/todoapp', 'model': 'gpt-5.4'})]
OLD = [  # generation 1: user_message event + response_item copies
    _L('2026-03-13T09:00:02Z', 'response_item', _msg('user', '저장소는 SQLite로 하자', 'input_text')),
    _L('2026-03-13T09:00:02Z', 'event_msg', {'type': 'user_message', 'message': '저장소는 SQLite로 하자'}),
    _L('2026-03-13T09:00:09Z', 'response_item', _msg('assistant', 'SQLite로 구성했습니다.')),
    _L('2026-03-13T09:00:09Z', 'event_msg', {'type': 'agent_message', 'message': 'SQLite로 구성했습니다.'})]
NEW = [  # the same session resumed by a newer Codex: typed items only, content type "Text"
    _item('2026-03-13T10:00:02Z', {'type': 'UserMessage', 'id': 'u2', 'content': [{'type': 'text', 'text': '아니, PostgreSQL로 바꾸자'}]}),
    _item('2026-03-13T10:00:30Z', {'type': 'AgentMessage', 'id': 'a2', 'content': [{'type': 'Text', 'text': 'PostgreSQL로 바꿨습니다.'}], 'phase': 'final_answer'})]

class ReviewFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.sess = os.path.join(self.tmp, 's'); os.makedirs(self.sess)
        self.f = os.path.join(self.sess, f'rollout-2026-03-13T09-00-00-{SID}.jsonl')
    def tearDown(self): shutil.rmtree(self.tmp)
    def write(self, rows): open(self.f, 'w').write(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    def episodes(self): return EP.build(self.f)

    def test_p1_mixed_generations(self):
        """old user_message turns + new UserMessage turns in one file: both requests, each with its own reply"""
        self.write(HEAD + OLD + NEW)
        self.assertEqual([(e['messages']['L1']['request'], e['messages']['L1']['final_reply']) for e in self.episodes()],
                         [('저장소는 SQLite로 하자', 'SQLite로 구성했습니다.'), ('아니, PostgreSQL로 바꾸자', 'PostgreSQL로 바꿨습니다.')])
        self.assertEqual([(r, x) for r, _, x in T.read(self.f)['messages']],
                         [('user', '저장소는 SQLite로 하자'), ('assistant', 'SQLite로 구성했습니다.'),
                          ('user', '아니, PostgreSQL로 바꾸자'), ('assistant', 'PostgreSQL로 바꿨습니다.')])

    def test_p1_mixed_incremental_decisions(self):
        from agentmem.decisions import store as DS
        p = os.path.join(self.tmp, 'agentmem.toml')
        open(p, 'w').write(f'[data]\ndir = "data"\nlayout = "single"\n[[sources]]\npath = "{self.sess}"\n[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n')
        cfg = C.load(p); con = DS.connect(cfg.p('decisions.db'))
        self.write(HEAD + OLD); DS.ingest(con, cfg, [self.f], log=lambda *a: None)
        self.write(HEAD + OLD + NEW); DS.ingest(con, cfg, [self.f], log=lambda *a: None)
        self.assertEqual([c for (c,) in con.execute('SELECT content FROM messages ORDER BY seq')],
                         ['저장소는 SQLite로 하자', 'SQLite로 구성했습니다.', '아니, PostgreSQL로 바꾸자', 'PostgreSQL로 바꿨습니다.'])

    def test_p1_agent_message_only(self):
        """a turn whose reply is only an AgentMessage item with "Text" blocks"""
        self.write(HEAD + NEW)
        self.assertEqual(self.episodes()[0]['messages']['L1']['final_reply'], 'PostgreSQL로 바꿨습니다.')
        self.assertEqual([r for r, _, _ in T.read(self.f)['messages']], ['user', 'assistant'])

    def test_p1_rollback(self):
        """thread_rolled_back {num_turns: 1} undoes the last turn: gone from both stores, its decision abandoned"""
        from agentmem.decisions import store as DS
        p = os.path.join(self.tmp, 'agentmem.toml')
        open(p, 'w').write(f'[data]\ndir = "data"\nlayout = "single"\n[[sources]]\npath = "{self.sess}"\n[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n')
        cfg = C.load(p); con = DS.connect(cfg.p('decisions.db'))
        edit = [_L('2026-03-13T10:00:10Z', 'response_item', {'type': 'custom_tool_call', 'call_id': 'p1', 'name': 'apply_patch',
                    'input': '*** Begin Patch\n*** Update File: /work/todoapp/db.py\n@@\n-ENGINE = "sqlite"\n+ENGINE = "postgresql"\n*** End Patch'}),
                _L('2026-03-13T10:00:11Z', 'response_item', {'type': 'custom_tool_call_output', 'call_id': 'p1', 'output': 'Success. Updated the following files:\nM /work/todoapp/db.py'})]
        self.write(HEAD + OLD + NEW[:1] + edit + NEW[1:]); DS.ingest(con, cfg, [self.f], log=lambda *a: None)
        con.execute("INSERT INTO decisions(decision_id,session_id,decision,msg_seq,decided_at,status,scope) VALUES ('D-001',?,'저장소는 PostgreSQL',2,'2026-03-13T10:00:02Z','active','todoapp')", (SID,))
        con.execute("UPDATE sessions SET extracted_upto=3"); con.commit()
        back = [_L('2026-03-13T10:05:00Z', 'event_msg', {'type': 'thread_rolled_back', 'num_turns': 1}),
                _item('2026-03-13T10:06:00Z', {'type': 'UserMessage', 'id': 'u3', 'content': [{'type': 'text', 'text': '그대로 SQLite 쓰고 인덱스만 추가해'}]})]
        self.write(HEAD + OLD + NEW[:1] + edit + NEW[1:] + back)
        eps = self.episodes()
        self.assertEqual([e['messages']['L1']['request'] for e in eps], ['저장소는 SQLite로 하자', '그대로 SQLite 쓰고 인덱스만 추가해'])
        self.assertFalse(any(m.get('file') for e in eps for m in e['modifications']))          # the undone turn's edit too
        st = DS.ingest(con, cfg, [self.f], log=lambda *a: None)
        self.assertEqual((st.get('rewound'), st.get('abandoned')), (1, 1))
        self.assertEqual(dict(con.execute('SELECT decision_id, status FROM decisions')), {'D-001': 'abandoned'})
        self.assertEqual([c for (c,) in con.execute('SELECT content FROM messages ORDER BY seq')],
                         ['저장소는 SQLite로 하자', 'SQLite로 구성했습니다.', '그대로 SQLite 쓰고 인덱스만 추가해'])
        self.write(HEAD + OLD + [_L('2026-03-13T10:07:00Z', 'event_msg', {'type': 'thread_rolled_back', 'num_turns': 5})])   # more turns than exist
        self.assertEqual(self.episodes(), [])
        DS.ingest(con, cfg, [self.f], log=lambda *a: None)
        self.assertEqual(con.execute('SELECT count(*) FROM messages').fetchone()[0], 0)

    def test_p2_aborted_turn(self):
        rows = HEAD + [
            _L('2026-03-13T09:00:02Z', 'event_msg', {'type': 'user_message', 'message': '전체 리팩터링 해줘'}),
            _L('2026-03-13T09:00:05Z', 'response_item', _msg('assistant', '먼저 구조를 살펴보겠습니다.', phase='commentary')),
            _L('2026-03-13T09:00:06Z', 'event_msg', {'type': 'turn_aborted', 'reason': 'interrupted'}),
            _L('2026-03-13T09:01:00Z', 'event_msg', {'type': 'user_message', 'message': '파일 하나만 해'}),
            _L('2026-03-13T09:01:05Z', 'response_item', _msg('assistant', '살펴보는 중입니다.', phase='commentary')),
            _L('2026-03-13T09:01:30Z', 'response_item', _msg('assistant', 'todo.py만 정리했습니다.', phase='final_answer'))]
        self.write(rows); eps = self.episodes()
        self.assertEqual([(e['turns']['interrupts'], e['messages']['L1']['final_reply']) for e in eps], [(1, ''), (0, 'todo.py만 정리했습니다.')])

    def test_internal_turns_are_not_requests(self):
        """a turn Codex starts itself (only injected response_item input) and the model-input copy of a typed request"""
        ts = lambda t: _L(t, 'event_msg', {'type': 'task_started'})
        self.write(HEAD + [ts('2026-03-13T09:00:01Z'),
            _L('2026-03-13T09:00:02Z', 'response_item', _msg('user', '긴 맥락 복사본: 저장소는 SQLite로 하자 ...', 'input_text')),
            _item('2026-03-13T09:00:02Z', {'type': 'UserMessage', 'content': [{'type': 'text', 'text': '저장소는 SQLite로 하자'}]}),
            _L('2026-03-13T09:00:09Z', 'response_item', _msg('assistant', 'SQLite로 구성했습니다.')),
            ts('2026-03-13T09:10:00Z'),
            _L('2026-03-13T09:10:01Z', 'response_item', _msg('user', '<codex_internal_context>goal: continue</codex_internal_context>', 'input_text')),
            _L('2026-03-13T09:10:09Z', 'response_item', _msg('assistant', '계속 진행했습니다.'))])
        self.assertEqual([e['messages']['L1']['request'] for e in self.episodes()], ['저장소는 SQLite로 하자'])

# ------------------------------------------------------------------ review of #12 (66579de)
def _turn(t0, request, reply, cmd_out, code, s=0):
    """one Codex turn starting at t0 (YYYY-MM-DDTHH:MM) + s seconds: task_started, request, a test run, reply"""
    at = lambda k: f'{t0}:{s + k:02d}Z'; cid = f'c{t0[-2:]}{s}'
    return [_L(at(0), 'event_msg', {'type': 'task_started'}),
            _L(at(1), 'event_msg', {'type': 'user_message', 'message': request}),
            _L(at(2), 'response_item', {'type': 'function_call', 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'pytest -q'}), 'call_id': cid}),
            _L(at(3), 'response_item', {'type': 'function_call_output', 'call_id': cid, 'output': f'Process exited with code {code}\nOutput:\n{cmd_out}'}),
            _L(at(4), 'response_item', _msg('assistant', reply)),
            _L(at(5), 'event_msg', {'type': 'task_complete'})]

class ReviewFixes2(unittest.TestCase):
    setUp, tearDown, write, episodes = ReviewFixes.setUp, ReviewFixes.tearDown, ReviewFixes.write, ReviewFixes.episodes

    def cfg(self):
        p = os.path.join(self.tmp, 'agentmem.toml')
        open(p, 'w').write(f'[data]\ndir = "data"\nlayout = "single"\n[[sources]]\npath = "{self.sess}"\nglob = "**/*.jsonl"\n'
                           '[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n')
        return C.load(p)

    def test_p1_same_text_in_two_turns(self):
        """the same request and the same reply within 15 s, in two turns: two episodes, each with its own outcome"""
        self.write(HEAD + _turn('2026-03-13T09:00', 'Run the tests again.', 'Done.', '3 passed', 0)
                        + _turn('2026-03-13T09:00', 'Run the tests again.', 'Done.', '1 failed', 1, s=8))
        eps = self.episodes()
        self.assertEqual([(e['messages']['L1']['request'], e['messages']['L1']['final_reply']) for e in eps], [('Run the tests again.', 'Done.')] * 2)
        self.assertEqual([[m['outcome'] for m in e['modifications'] if m['kind'] == 'check'] for e in eps], [['passed'], ['failed']])
        self.assertEqual([r for r, _, _ in T.read(self.f)['messages']], ['user', 'assistant', 'user', 'assistant'])

    def test_p1_rolled_back_decision_not_in_episode(self):
        """after a rollback the previous episode keeps its own end time, and its L1.decisions skip abandoned ones"""
        from agentmem.decisions import store as DS
        from agentmem import episode_store as ES
        cfg = self.cfg(); con = DS.connect(cfg.p('decisions.db'))
        a = _turn('2026-03-13T09:00', '저장소는 SQLite로 하자', 'SQLite로 구성했습니다.', 'ok', 0)
        b = _turn('2026-03-13T09:10', '아니, PostgreSQL로 바꾸자', 'PostgreSQL로 바꿨습니다.', 'ok', 0)
        self.write(HEAD + a + b); DS.ingest(con, cfg, [self.f], log=lambda *x: None)
        con.execute("INSERT INTO decisions(decision_id,session_id,decision,msg_seq,decided_at,status,scope) VALUES ('D-1',?,'저장소는 SQLite',1,'2026-03-13T09:00:04Z','active','todoapp')", (SID,))
        con.execute("INSERT INTO decisions(decision_id,session_id,decision,msg_seq,decided_at,status,scope) VALUES ('D-2',?,'저장소는 PostgreSQL',2,'2026-03-13T09:10:01Z','active','todoapp')", (SID,))
        con.execute('UPDATE sessions SET extracted_upto=3'); con.commit()
        back = [_L('2026-03-13T09:20:00Z', 'event_msg', {'type': 'thread_rolled_back', 'num_turns': 1})]
        later = _turn('2026-03-13T09:30', '인덱스만 추가해', '인덱스를 추가했습니다.', 'ok', 0)
        self.write(HEAD + a + b + back + later); DS.ingest(con, cfg, [self.f], log=lambda *x: None)
        self.assertEqual(dict(con.execute('SELECT decision_id, status FROM decisions')), {'D-1': 'active', 'D-2': 'abandoned'})
        out = EP.build(self.f, with_session=True); e1 = out['episodes'][0]
        self.assertEqual(e1['time']['end'], '2026-03-13T09:00:04Z')                       # not stretched to the rolled-back turn
        econ = ES.connect(os.path.join(self.tmp, 'e.db')); ES.put(econ, out['session'], out['episodes']); econ.commit()
        got = ES.episode(econ, e1['episode_id'], dcon=con)['messages']['L1']['decisions']
        self.assertEqual([d['id'] for d in got], ['D-1'])
        con.execute("UPDATE decisions SET decided_at='2026-03-13T09:00:03Z' WHERE decision_id='D-2'")   # inside the range: still left out
        self.assertEqual([d['id'] for d in ES.episode(econ, e1['episode_id'], dcon=con)['messages']['L1']['decisions']], ['D-1'])

    def test_p2_plan_counts_from_the_rewind(self):
        """a rolled-back turn replaced by one with the same number of messages: --plan counts the replaced part"""
        from agentmem.decisions import store as DS
        cfg = self.cfg(); con = DS.connect(cfg.p('decisions.db'))
        a = _turn('2026-03-13T09:00', '저장소는 SQLite로 하자', 'SQLite로 구성했습니다.', 'ok', 0)
        b = _turn('2026-03-13T09:10', '아니, PostgreSQL로 바꾸자', 'PostgreSQL로 바꿨습니다.', 'ok', 0)
        self.write(HEAD + a + b); DS.ingest(con, cfg, [self.f], log=lambda *x: None); con.close()
        c = _turn('2026-03-13T09:30', '인덱스만 추가해', '인덱스를 추가했습니다.', 'ok', 0)
        self.write(HEAD + a + b + [_L('2026-03-13T09:20:00Z', 'event_msg', {'type': 'thread_rolled_back', 'num_turns': 1})] + c)
        self.assertGreater(P.plan(cfg)['new_text_chars'], 0)

    def test_p2_masking_matches_the_decision_store(self):
        self.write(HEAD + _turn('2026-03-13T09:00', 'DB 접속은 password=hunter2-fake 로 해', 'password: hunter2-fake 로 설정했습니다.', 'token=abc123fake', 0))
        e = self.episodes()[0]; blob = json.dumps(e, ensure_ascii=False)
        self.assertNotIn('hunter2-fake', blob); self.assertNotIn('abc123fake', blob)
        self.assertIn('password=[MASKED]', e['messages']['L1']['request'])
        self.assertFalse(any('hunter2-fake' in x for _, _, x in T.read(self.f)['messages']))
