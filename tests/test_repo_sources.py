"""Decisions against the repository: git commits (landed / still in HEAD), documents (agrees / contradicts, LLM scripted),
GitHub issues and PRs (gh scripted). Offline: a throwaway git repository, no network."""
import json, os, shutil, subprocess, tempfile, unittest
from agentmem import config as C, transcripts as T, episode_store as ES, llm as L, code as CODE, docs as DOCS, github as GH, server as SV
from agentmem.decisions import store as DS, files as FL

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
B = 'bbbbbbbb-0000-4000-8000-000000000002'

def git(repo, *a, date=None):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t')
    if date: env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(['git', '-C', repo, *a], check=True, capture_output=True, text=True, env=env).stdout.strip()

def commit(repo, files, msg, date):
    for f, text in files.items():
        p = os.path.join(repo, f); os.makedirs(os.path.dirname(p), exist_ok=True)
        if text is None: os.remove(p)
        else: open(p, 'w').write(text)
    git(repo, 'add', '-A'); git(repo, 'commit', '-q', '-m', msg, date=date)
    return git(repo, 'rev-parse', 'HEAD')

class Repo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); repo = cls.repo = os.path.join(cls.tmp, 'todoapp'); os.makedirs(repo); git(repo, 'init', '-q', '-b', 'main')
        commit(repo, {'db.py': 'import sqlite3\nENGINE_URL = "sqlite:///todo.db"\n', 'docs/SPEC.md': '# todoapp\n\n## 저장소\n저장소는 SQLite 파일 하나를 쓴다. Postgres 같은 서버 DB는 쓰지 않는다.\n\n## 화면\n목록 화면만 있다.\n'},
               'init', '2026-03-01T09:05:00Z')
        cls.landed = commit(repo, {'db.py': 'import sqlite3\nENGINE_URL = "postgresql://localhost/todo"\n',
                                   'tests/conftest.py': 'from pytest_postgresql import factories\n'}, 'storage: postgres (#7)', '2026-03-10T15:00:00Z')
        p = os.path.join(cls.tmp, 'agentmem.toml')
        open(p, 'w').write(f'[data]\ndir = "data"\n[[sources]]\npath = "{FIX}/claude"\nglob = "**/*.jsonl"\n'
                           f'[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\nrepo = "{repo}"\ngithub = "acme/todoapp"\n[dense]\nenabled = false\n')
        cls.cfg = C.load(p); L.configure(data_dir=cls.cfg.root()); cls.pc = pc = cls.cfg.for_project('todoapp')
        files = T.find(cls.cfg); con = cls.con = DS.connect(pc.p('decisions.db')); econ = cls.econ = ES.connect(pc.p('episodes.db'))
        DS.ingest(con, cls.cfg, files, log=lambda *a: None)
        ES.ingest(econ, files, dict(con.execute('SELECT raw_path, project FROM sessions')).get, log=lambda *a: None)
        at = con.execute('SELECT ts FROM messages WHERE session_id=? AND seq=0', (B,)).fetchone()[0]
        con.execute("""INSERT INTO decisions(decision_id,session_id,decision,reason,quote,msg_seq,decided_at,status,scope,step)
                       VALUES ('D-001',?,'저장소를 Postgres로 바꾼다.','동시 쓰기 락 에러','저장소를 Postgres로 바꾸자. 이슈 #3 참고',0,?,'active','todoapp',1)""", (B, at))
        con.commit(); FL.build(con, econ)
    @classmethod
    def tearDownClass(cls): cls.con.close(); shutil.rmtree(cls.tmp)

    def test_1_commits(self):
        st = CODE.run(self.con, self.econ, self.pc, log=lambda *a: None)
        self.assertEqual((st['new_commits'], st['landed'], st['unmapped_files']), (2, 1, 0))   # conftest.py: a later request's edit
        c = CODE.code_of(self.con, 'D-001')
        self.assertEqual(c['in_head'], 'yes')
        self.assertEqual({f['file']: f['landed']['sha'] for f in c['files']}, {'/work/todoapp/db.py': self.landed})   # /work/... -> repo by suffix
        # someone changes it back by hand later: no longer in the code
        commit(self.repo, {'db.py': 'import sqlite3\nENGINE_URL = "mysql://localhost/todo"\n'}, 'mysql', '2026-03-20T10:00:00Z')
        st = CODE.run(self.con, self.econ, self.pc, log=lambda *a: None)
        self.assertEqual(st['new_commits'], 1)
        c = CODE.code_of(self.con, 'D-001')
        self.assertEqual((c['files'][0]['in_head'], c['in_head']), ('no', 'no'))
        self.assertEqual(c['files'][0]['landed']['subject'], 'storage: postgres (#7)')                          # landed stays

    def test_2_docs(self):
        calls = []
        import re
        sec = lambda p: re.findall(r'### 절 (\S+)', p)
        def fake(prompt, step, **kw):
            calls.append(prompt)
            return {'items': [{'decision': 'D-001', 'section': s_, 'relation': 'contradicts', 'note': 'SPEC은 SQLite만 쓴다고 한다.'} for s_ in sec(prompt)]}, 0.0
        saved = DOCS.llm; DOCS.llm = fake
        try:
            st = DOCS.run(self.con, self.pc, log=lambda *a: None)
            self.assertEqual((st['documents'], st['contradicts'], len(calls)), (1, 1, 1))
            self.assertIn('저장소는 SQLite 파일 하나를 쓴다', calls[0]); self.assertNotIn('목록 화면만 있다', calls[0])   # only the close section
            self.assertEqual(DOCS.docs_of(self.con, 'D-001'), [{'path': 'docs/SPEC.md', 'heading': 'todoapp > 저장소', 'relation': 'contradicts',
                                                                 'note': 'SPEC은 SQLite만 쓴다고 한다.'}])
            self.assertEqual(DOCS.run(self.con, self.pc, log=lambda *a: None)['candidates'], 0); self.assertEqual(len(calls), 1)  # judged once
            DOCS.llm = lambda p, s_, **k: ({'note': 'no items'}, 0.0)                                     # a reply without items
            self.con.execute('DELETE FROM decision_docs'); self.con.commit()
            st = DOCS.run(self.con, self.pc, log=lambda *a: None)
            self.assertEqual((st['failed'], st['judged']), (1, 0))                                        # not stored as unrelated
            self.assertEqual(self.con.execute('SELECT count(*) FROM decision_docs_none').fetchone()[0], 0)
            DOCS.llm = lambda p, s_, **k: ({'items': []}, 0.0)                                            # silent on the section
            self.assertEqual(DOCS.run(self.con, self.pc, log=lambda *a: None)['unanswered'], 1)
            DOCS.llm = fake; DOCS.run(self.con, self.pc, log=lambda *a: None)
            # the section changes and its new text is not judged (failed call): the old judgment is not shown with it
            commit(self.repo, {'docs/SPEC.md': '# todoapp\n\n## 저장소\n저장소는 Postgres 서버를 쓴다. 이제 MySQL도 지원한다.\n'}, 'docs2', '2026-03-22T10:00:00Z')
            DOCS.llm = lambda p, s_, **k: ({'oops': 1}, 0.0)
            DOCS.run(self.con, self.pc, log=lambda *a: None)
            self.assertEqual(DOCS.docs_of(self.con, 'D-001'), [])
            DOCS.llm = fake
            commit(self.repo, {'docs/SPEC.md': '# todoapp\n\n## 저장소\n저장소는 Postgres 서버를 쓴다. 테스트는 pytest-postgresql.\n'}, 'docs', '2026-03-21T10:00:00Z')
            DOCS.llm = lambda p, s, **k: ({'items': [{'decision': 'D-001', 'section': s_, 'relation': 'agrees', 'note': '같다'} for s_ in sec(p)]}, 0.0)
            st = DOCS.run(self.con, self.pc, log=lambda *a: None)
            self.assertEqual((st['changed'], st['agrees']), (1, 1))                                               # changed section judged again
            self.assertEqual(DOCS.docs_of(self.con, 'D-001')[0]['relation'], 'agrees')
        finally: DOCS.llm = saved

    def test_3_github(self):
        CODE.run(self.con, self.econ, self.pc, log=lambda *a: None)
        def api(path, *a):
            if path.startswith('repos/acme/todoapp/issues'):
                return [{'number': 3, 'title': '동시 쓰기 락 에러', 'state': 'closed', 'html_url': 'https://github.com/acme/todoapp/issues/3', 'user': {'login': 'u'}},
                        {'number': 5, 'title': '저장소 문서', 'state': 'open', 'html_url': 'https://github.com/acme/todoapp/issues/5'},
                        {'number': 7, 'title': 'storage: postgres', 'state': 'closed', 'html_url': 'https://github.com/acme/todoapp/pull/7', 'body': 'Fixes #5',
                         'pull_request': {'merged_at': '2026-03-10T16:00:00Z'}}]
            if path == f'repos/acme/todoapp/commits/{self.landed}/pulls': return [{'number': 7}]
            if '/commits/' in path: return []
            raise AssertionError(path)
        st = GH.run(self.con, self.pc, log=lambda *a: None, api=api)
        self.assertEqual(st['fetched'], 3)
        got = {(x['number'], x['kind'], tuple(x['via'])) for x in GH.links_of(self.con, 'D-001')}
        self.assertEqual(got, {(7, 'pr', ('pr',)), (5, 'issue', ('closes',)), (3, 'issue', ('mentioned',))})
        self.assertEqual(GH.slug_of(self.pc), 'acme/todoapp')

    def test_3b_pr_opened_after_the_commit(self):          # re-review: an empty answer marked the commit as checked
        from datetime import datetime, timezone
        CODE.run(self.con, self.econ, self.pc, log=lambda *a: None)
        self.con.execute('DELETE FROM commit_prs'); self.con.execute('DELETE FROM commit_prs_checked'); self.con.commit()
        soon = datetime(2026, 3, 12, tzinfo=timezone.utc)
        api = lambda path, *a: []                                                   # no PR yet
        GH.sync_commit_prs(self.con, 'acme/todoapp', api, now=soon)
        self.assertEqual(self.con.execute('SELECT count(*) FROM commit_prs_checked').fetchone()[0], 0)
        api = lambda path, *a: [{'number': 8, 'title': 'late PR'}] if path.endswith(f'{self.landed}/pulls') else []
        st = GH.sync_commit_prs(self.con, 'acme/todoapp', api, now=soon)            # next run: the PR exists now
        self.assertEqual(st['commit_pr_links'], 1)
        self.assertIn((self.landed, 8), self.con.execute('SELECT sha, number FROM commit_prs').fetchall())
        self.con.execute('DELETE FROM commit_prs_checked'); self.con.commit()
        GH.sync_commit_prs(self.con, 'acme/todoapp', lambda path, *a: [], now=datetime(2026, 6, 1, tzinfo=timezone.utc))
        self.assertGreater(self.con.execute('SELECT count(*) FROM commit_prs_checked').fetchone()[0], 0)   # old enough: settled

    def test_4_in_decision_object(self):
        SV.setup(self.cfg, llm_on=False, dense_on=False, log=False); SV.select('todoapp')
        from agentmem import answer as Q, mcp as M
        o = SV.decision_obj(sqlite3_connect(self.pc.p('episodes.db')), self.con, Q, 'D-001')
        self.assertEqual(o['code']['in_head'], 'no')                  # reverted by hand in test_1; self.assertIsInstance(o['docs'], list); self.assertIsInstance(o['links'], list)
        f = M.call_tool(self.cfg, 'memory_file', {'file': 'db.py', 'scope': 'todoapp'})
        d = (f.get('structuredContent') or f)['decisions'][0]
        self.assertEqual(set(d) >= {'code', 'docs', 'links', 'conflicts', 'why'}, True)

def sqlite3_connect(p):
    import sqlite3; return sqlite3.connect(p)

if __name__ == '__main__':
    unittest.main()
