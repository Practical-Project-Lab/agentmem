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
        self.assertEqual([r for r, _, _ in t['messages']], ['user', 'assistant', 'user', 'user', 'assistant'])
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
            self.assertEqual(d.execute('SELECT count(*) FROM messages').fetchone()[0], 5)
        finally: shutil.rmtree(tmp)

if __name__ == '__main__':
    unittest.main()
