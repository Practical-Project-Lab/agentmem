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

    def test_p2_file_change_links_to_a_call(self):
        """typed FileChange edits get an apply_patch tool call at the same seq (the repository check joins on it)"""
        out = EP.build(G3, with_session=True); e = out['episodes'][0]
        m = next(x for x in e['modifications'] if x['kind'] == 'edit')
        call = next(x for x in e['messages']['L3']['items'] if x['seq'] == m['seq'])
        self.assertEqual(call['tool'], 'apply_patch')
        self.assertIn('*** Update File: /work/notes/notes.py', call['input']['patch'])
        self.assertIn('+    return [n for n in NOTES if q.lower() in n.lower()]', call['input']['patch'])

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
