"""Document pack (team template T3) offline: sections, sources, flags, prompt (IR / I0), REST + MCP + generation (scripted LLM)."""
import json, shutil, tempfile, unittest
from agentmem import docpack as DP, mcp as M, server as SV, episode_store as ES
from test_mcp import build, B, META

class DocPack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); cls.path, cls.cfg = build(cls.tmp)
        SV.setup(cls.cfg, llm_on=True, dense_on=False, log=False)
        cls.saved = DP.llm
        def fake(prompt, step, **kw):
            if step == 'doc_assign': return {'items': [{'id': 'D-001', 'section': 'flow'}]}, 0.001
            assert step == 'doc_generate' and kw.get('text'); fake.prompt = prompt
            return '# 저장소 전환\n## 기능 요약\n...', 0.002
        DP.llm = fake; cls.fake = fake
    @classmethod
    def tearDownClass(cls): DP.llm = cls.saved; shutil.rmtree(cls.tmp)

    def test_abandoned_decision_not_in_pack(self):     # re-review: a decision of a dropped pi branch is no fact
        import sqlite3
        con = sqlite3.connect(self.cfg.for_project('todoapp').p('decisions.db'))
        con.execute("""INSERT INTO decisions(decision_id,session_id,decision,quote,msg_seq,decided_at,status,scope,step)
                       SELECT 'D-009', session_id, '저장소는 YAML 파일', 'YAML', msg_seq, decided_at, 'abandoned', scope, 1 FROM decisions WHERE decision_id='D-001'""")
        con.commit()
        saved = DP.llm
        DP.llm = lambda p, step, **kw: ({'items': [{'id': d, 'section': 'flow'} for d in ('D-001', 'D-009')]}, 0.0) if step == 'doc_assign' else saved(p, step, **kw)
        try: p = self.pack()['pack']
        finally: DP.llm = saved; con.execute("DELETE FROM decisions WHERE decision_id='D-009'"); con.commit(); con.close()
        self.assertNotIn('YAML', json.dumps(p, ensure_ascii=False))

    def pack(self, **kw):
        return SV.document_pack({'feature': '저장소 Postgres 전환', 'purpose': '새 담당자가 저장소 전환을 이어받도록', **kw})[1]

    def test_sections_and_sources(self):
        out = self.pack(episode_ids=[f'{B}#1'], render=True)
        p = out['pack']; secs = {s['title']: s for s in p['sections']}
        self.assertEqual([s['title'] for s in p['sections']][:6], DP.REQUIRED)            # required sections in T3 order
        self.assertEqual(secs['기능 요약']['facts'][0]['source'], {'session': B[:8], 'seq': 0})
        self.assertEqual(secs['내부 처리 흐름']['facts'][0]['id'], 'D-001')                 # LLM sorted the decision into flow
        self.assertIn('동시 쓰기 락 에러', secs['설계 의도']['facts'][0]['text'])            # why_block line, recorded reason
        self.assertTrue(any(f['kind'] == 'change' and 'db.py' in f['text'] for f in secs['변경 및 검증']['facts']))
        kinds = {f['kind'] for f in secs['주의사항과 미확인 정보']['facts']}
        self.assertTrue({'no_check', 'no_test'} <= kinds)
        self.assertEqual(secs['핵심 코드와 위치']['facts'][0]['source']['file'], 'db.py')    # relative to the project root
        self.assertIn('사용자 관점의 동작', p['missing_required'])
        self.assertIn('(세션 bbbbbbbb #0', out['prompt_block'])
        self.assertIn('(자료 없음 → 문서에는 "확인되지 않음")', out['prompt_block'])

    def test_search_picks_episodes_and_follow_ups(self):
        p = self.pack(scope='todoapp', max_items=2)['pack']
        self.assertEqual(len(p['episodes']), 2)
        self.assertEqual(p['episodes'], sorted(p['episodes'], key=lambda i: ES.episode(ES.connect(self.cfg.for_project('todoapp').p('episodes.db')), i)['time']['start']))
        if p['episodes'][1:]:
            self.assertTrue(any(f['kind'] == 'follow_up_report' for s in p['sections'] for f in s['facts']))

    def test_prompt_conditions(self):
        p = self.pack(episode_ids=[f'{B}#1'])['pack']
        ir, i0 = DP.prompt(p, 'SRC', 'IR'), DP.prompt(p, 'SRC', 'I0')
        for t in (ir, i0):
            self.assertIn('적응형 혼합형', t); self.assertIn('## 주의사항과 미확인 정보', t); self.assertTrue(t.endswith('최종 Markdown 문서 본문만 출력하라.'))
        self.assertIn('[추가 입력: 과거 작업 이력 (RAG)', ir); self.assertNotIn('과거 작업 이력', i0)
        self.assertIn('7. (RAG 조건)', ir); self.assertNotIn('7. (RAG 조건)', i0)
        self.assertEqual(DP.numbered('a.py', 'x\ny').splitlines(), ['===== SOURCE a.py =====', 'L0001: x', 'L0002: y'])

    def test_generate_and_answer_want(self):
        out = self.pack(episode_ids=[f'{B}#1'], generate=True)
        self.assertTrue(out['document'].startswith('# 저장소 전환')); self.assertEqual(out['source_used'], 'recorded_diffs')
        self.assertIn('(SOURCE 없음)', self.fake.prompt)                                # fixture edit has no recorded diff
        with self.assertRaises(SV.ApiError):                                            # no outside files as SOURCE
            self.pack(episode_ids=[f'{B}#1'], generate=True, source=DP.numbered('db.py', 'import psycopg'))
        out = self.pack(episode_ids=[f'{B}#1'], generate=True, cond='I0')
        self.assertNotIn('과거 작업 이력', self.fake.prompt)
        from agentmem import answer as Q
        saved = Q.llm
        Q.llm = lambda prompt, step, **kw: ({'answers': [{'id': 'D-001', 'evidence': '저장소를 Postgres로 바꾼다'}]} if step == 'query_answer'
                                            else {'answers': True, 'partial': False}, 0.0)
        try: a = SV.answer({'query': '저장소는 무엇으로 하기로 했나?', 'scope': 'todoapp', 'want': {'template': 'doc_t3'}})[1]
        finally: Q.llm = saved
        self.assertEqual(a['document_pack']['pack']['episodes'], [f'{B}#1'])           # the answered decision's episode

    def test_mcp_and_errors(self):
        r = M.handle(self.cfg, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                'params': {**META, 'name': 'memory_doc_pack', 'arguments': {'feature': '저장소', 'episode_ids': [f'{B}#1']}}})['result']
        self.assertFalse(r['isError']); self.assertEqual(r['structuredContent']['pack']['template'], 'T3')
        for bad in ({}, {'feature': 'x', 'files': 'db.py'}, {'feature': 'x', 'episode_ids': ['nope#1']}, {'feature': 'x', 'cond': 'I9'}):
            with self.assertRaises(SV.ApiError): SV.document_pack(bad)

if __name__ == '__main__':
    unittest.main()
