"""Entire CLI compact transcripts (agent-neutral checkpoint transcripts) and [[sources]] project."""
import json, os, shutil, sqlite3, tempfile, unittest
from agentmem import config as C, pipeline as P, llm as L, episodes as EP, transcripts as T

SID = '5f0c1d2e-0000-4000-8000-00000000e001'

def rec(typ, ts, content, agent='Codex', **kw):
    return dict({'v': 1, 'agent': agent, 'cli_version': 'dev', 'type': typ, 'ts': ts, 'content': content}, **kw)

LINES = [
    rec('user', '2026-03-01T10:00:00Z', [{'id': 'u1', 'text': 'checkpoint push는 origin 말고 checkpoint_remote로 보내자'}]),
    rec('assistant', '2026-03-01T10:00:05Z', [
        {'type': 'text', 'text': '설정을 확인하겠습니다.'},
        {'type': 'tool_use', 'id': 't1', 'name': 'exec_command', 'input': {'cmd': 'go test ./cmd/...', 'workdir': '/w/cli'},
         'result': {'output': 'ok  entire.io/cli 0.4s', 'status': 'success'}},
        {'type': 'tool_use', 'id': 't2', 'name': 'apply_patch',
         'input': {'input': '*** Begin Patch\n*** Update File: /w/cli/push.go\n@@\n-a\n+b\n*** Add File: /w/cli/push_test.go\n+x\n*** End Patch'},
         'result': {'output': 'Success', 'status': 'success'}}], id='a1'),
    rec('assistant', '2026-03-01T10:00:09Z', [{'type': 'text', 'text': 'checkpoint_remote를 쓰도록 바꿨습니다.'}], id='a2'),
    rec('user', '2026-03-01T10:01:00Z', [{'id': 'u2', 'text': '경고 문구도 고쳐줘'}]),
    rec('assistant', '2026-03-01T10:01:04Z', [
        {'type': 'tool_use', 'id': 't3', 'name': 'Edit', 'input': {'file_path': '/w/cli/warn.go', 'old_string': 'x', 'new_string': 'y'},
         'result': {'output': 'error: old_string not found', 'status': 'error'}},
        {'type': 'tool_use', 'id': 't4', 'name': 'Edit', 'input': {'file_path': '/w/cli/warn.go', 'old_string': 'a', 'new_string': 'b'}, 'result': None},
        {'type': 'text', 'text': '고쳤습니다.'}], id='a3'),
]

def write(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, 'w').write(''.join(json.dumps(x, ensure_ascii=False) + '\n' for x in lines))

class EntireFormat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.f = os.path.join(self.tmp, 'entire', f'{SID}.jsonl'); write(self.f, LINES)
    def tearDown(self): shutil.rmtree(self.tmp)

    def test_detect_and_episodes(self):
        self.assertEqual(EP.detect_format(self.f), 'entire')
        out = EP.build(self.f, 'entireio/cli', with_session=True)
        self.assertEqual(out['session']['session_id'], SID); self.assertEqual(out['session']['agent'], 'codex')
        e1, e2 = out['episodes']
        self.assertEqual(e1['messages']['L1']['request'], 'checkpoint push는 origin 말고 checkpoint_remote로 보내자')
        self.assertEqual(e1['messages']['L1']['final_reply'], 'checkpoint_remote를 쓰도록 바꿨습니다.')
        self.assertEqual(e1['source']['agent'], 'codex')
        kinds = [(m['kind'], m.get('file'), m['outcome']) for m in e1['modifications']]
        self.assertEqual([(k, o) for k, _, o in kinds if k == 'check'], [('check', 'passed')])          # exec_command cmd -> go test
        self.assertEqual([f for k, f, _ in kinds if k == 'edit'], ['/w/cli/push.go', '/w/cli/push_test.go'])   # apply_patch split per file
        self.assertEqual([(m['file'], m['attempt'], m['outcome']) for m in e2['modifications']],
                         [('/w/cli/warn.go', 1, 'error'), ('/w/cli/warn.go', 2, 'applied')])
        self.assertEqual(e2['time'], {'start': '2026-03-01T10:01:00Z', 'end': '2026-03-01T10:01:04Z'})

    def test_transcript_messages(self):
        t = T.read(self.f)
        self.assertEqual(t['session_id'], SID); self.assertEqual(t['format'], 'entire'); self.assertIsNone(t['cwd'])
        self.assertEqual([(r, x) for r, _, x in t['messages']],
                         [('user', 'checkpoint push는 origin 말고 checkpoint_remote로 보내자'), ('assistant', '설정을 확인하겠습니다.'),
                          ('assistant', 'checkpoint_remote를 쓰도록 바꿨습니다.'), ('user', '경고 문구도 고쳐줘'), ('assistant', '고쳤습니다.')])

class SourceProject(unittest.TestCase):
    """transcripts without a working directory go to the project their [[sources]] entry names"""
    def test_routing(self):
        tmp = tempfile.mkdtemp()
        try:
            write(os.path.join(tmp, 'entire', f'{SID}.jsonl'), LINES)
            codex = [{'timestamp': '2026-03-02T09:00:00Z', 'type': 'session_meta', 'payload': {'id': 'c0dec0de-0000-7000-8000-000000000001', 'cwd': '/w/redact'}},
                     {'timestamp': '2026-03-02T09:00:01Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'redact 규칙 정리해줘'}},
                     {'timestamp': '2026-03-02T09:00:05Z', 'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': '정리했습니다.'}}]
            write(os.path.join(tmp, 'codex', 'rollout-c0dec0de-0000-7000-8000-000000000001.jsonl'), codex)   # cwd says "redact"
            p = os.path.join(tmp, 'agentmem.toml')
            open(p, 'w').write('[data]\ndir = "data"\n[[sources]]\npath = "entire"\nproject = "entireio/cli"\n'
                               '[[sources]]\npath = "codex"\nproject = "entireio/cli"\n'
                               '[episodes]\nsummaries = false\n[dense]\nenabled = false\n')
            cfg = C.load(p); L.configure(data_dir=cfg.root())
            self.assertEqual({k: v['transcripts'] for k, v in P.plan(cfg)['projects'].items()}, {'entireio/cli': 2})
            P.update(cfg, ['ingest', 'episodes'], log=lambda *a: None)
            self.assertEqual(sorted(cfg.stores()), ['entireio/cli'])
            d = sqlite3.connect(cfg.for_project('entireio/cli').p('decisions.db'))
            self.assertEqual(d.execute('SELECT group_concat(DISTINCT project), sum(n_messages) FROM sessions').fetchone(), ('entireio/cli', 7))
            e = sqlite3.connect(cfg.for_project('entireio/cli').p('episodes.db'))
            self.assertEqual(e.execute('SELECT count(*), group_concat(DISTINCT agent) FROM episodes').fetchone(), (3, 'codex'))
        finally: shutil.rmtree(tmp)

    def test_bad_project_value(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, 'agentmem.toml'); open(p, 'w').write('[[sources]]\npath = "x"\nproject = ""\n')
            with self.assertRaises(ValueError): C.load(p)
        finally: shutil.rmtree(tmp)

if __name__ == '__main__': unittest.main()
