"""First build for pi and automatic updates: init --agent pi, one update at a time (--if-idle), extra pass. Offline."""
import json, os, shutil, subprocess, sys, tempfile, unittest
from agentmem import config as C, autoupdate as AU, pipeline as P, llm as L

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PI = os.path.join(FIX, 'pi', '2026-03-07T09-00-00_dddddddd-0000-4000-8000-000000000004.jsonl')
NO_LLM = ['ingest', 'episodes', 'files']

def cli(home, *args):
    return subprocess.run([sys.executable, '-m', 'agentmem', *args], cwd=ROOT, capture_output=True, text=True, timeout=120,
                          env={**os.environ, 'HOME': home, 'PYTHONPATH': ROOT, 'AGENTMEM_CONFIG': ''})

class PiInit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(); cls.saved_home = os.environ['HOME']; os.environ['HOME'] = cls.home   # config keeps "~/.pi/..."
        repo = os.path.join(cls.home, 'work', 'gir'); os.makedirs(os.path.join(repo, '.git')); os.makedirs(os.path.join(repo, 'src'))
        sess = os.path.join(cls.home, '.pi', 'agent', 'sessions')
        for i, cwd in enumerate([repo, os.path.join(repo, 'src'), '/work/notes']):          # two sessions in one repository
            d = os.path.join(sess, f'--{cwd.strip("/").replace("/", "-")}--'); os.makedirs(d, exist_ok=True)
            lines = open(PI).read().splitlines(); h = json.loads(lines[0]); h['cwd'] = cwd; h['id'] = f'dddddddd-0000-4000-8000-00000000001{i}'
            open(os.path.join(d, f'2026-03-07T09-00-0{i}_{h["id"]}.jsonl'), 'w').write('\n'.join([json.dumps(h)] + lines[1:]) + '\n')
        cls.repo = repo
        cls.r = cli(cls.home, 'init', '--agent', 'pi')
        cls.path = os.path.join(cls.home, '.agentmem', 'agentmem.toml')
    @classmethod
    def tearDownClass(cls): os.environ['HOME'] = cls.saved_home; shutil.rmtree(cls.home)

    def test_config(self):
        self.assertEqual(self.r.returncode, 0, self.r.stderr)
        cfg = C.load(self.path)
        self.assertEqual([s['path'] for s in cfg['sources']], [os.path.join(self.home, '.pi', 'agent', 'sessions')])
        self.assertEqual([(p['name'], p['match']) for p in cfg['projects']], [('gir', [self.repo]), ('notes', ['/work/notes'])])
        self.assertEqual(cfg.root(), os.path.join(self.home, '.agentmem', 'data'))
        self.assertNotEqual(cli(self.home, 'init', '--agent', 'pi').returncode, 0)                  # never overwrites

    def test_extension_install(self):
        r = cli(self.home, '-c', os.path.join(self.home, 'other.toml'), 'init', '--agent', 'pi', '--extension')
        self.assertEqual(r.returncode, 0, r.stderr)
        dst = os.path.join(self.home, '.pi', 'agent', 'extensions', 'agentmem-update.ts')
        self.assertIn('update", "--if-idle"', open(dst).read())

    def test_first_build_and_lock(self):
        cfg = C.load(self.path); cfg['episodes']['summaries'] = False; L.configure(data_dir=cfg.root())
        out = AU.run(cfg, NO_LLM, log=lambda *a: None)
        self.assertEqual(len(out), 1); self.assertEqual(sorted(cfg.stores()), ['gir', 'notes'])
        self.assertEqual(P.status(cfg)['sessions'], 3)
        with AU.lock(cfg):                                                  # an update is running
            with self.assertRaises(AU.Busy): AU.run(cfg, NO_LLM, log=lambda *a: None)
            self.assertIsNone(AU.run(cfg, NO_LLM, if_idle=True, log=lambda *a: None))
            self.assertTrue(os.path.exists(cfg.root('.update.pending')))
            r = cli(self.home, 'update', '--if-idle')                        # the hook's call from another process
            self.assertEqual(r.returncode, 0, r.stderr); self.assertIn('another update is running', r.stderr)
        # the running update saw the note: one more pass
        calls = []
        def fake(c, stages, log):
            calls.append(1)
            if len(calls) == 1: open(cfg.root('.update.pending'), 'w').write('x')
            return len(calls), {'total': {}}
        saved = P.update; P.update = fake
        try: out = AU.run(cfg, NO_LLM, log=lambda *a: None)
        finally: P.update = saved
        self.assertEqual(len(out), 2); self.assertFalse(os.path.exists(cfg.root('.update.pending')))

class ReviewFixes(unittest.TestCase):
    """review of #9: a request right after the last check is not lost; --plan stays read-only; emoji / Korean paths"""
    def setUp(self):
        self.home = tempfile.mkdtemp(); self.saved = os.environ['HOME']; os.environ['HOME'] = self.home
        p = os.path.join(self.home, 'agentmem.toml')
        open(p, 'w').write(f'[data]\ndir = "data"\n[[sources]]\npath = "{FIX}/claude"\n[[projects]]\nname = "todoapp"\nmatch = ["/work/todoapp"]\n'
                           '[episodes]\nsummaries = false\n[dense]\nenabled = false\n')
        self.cfg = C.load(p); self.path = p
    def tearDown(self): os.environ['HOME'] = self.saved; shutil.rmtree(self.home)

    def test_request_after_last_check(self):
        from contextlib import contextmanager
        real, calls, fired = AU.lock, [], []
        @contextmanager
        def late(cfg):
            with real(cfg):
                yield
                if not fired:                  # holder checked for a note and is about to release: a request arrives now
                    fired.append(1); self.assertIsNone(AU.run(cfg, NO_LLM, if_idle=True, log=lambda *a: None))
        saved = P.update; P.update = lambda c, st, log: (calls.append(1), (len(calls), {'total': {}}))[1]; AU.lock = late
        try: out = AU.run(self.cfg, NO_LLM, log=lambda *a: None)
        finally: P.update = saved; AU.lock = real
        self.assertEqual(len(calls), 2); self.assertEqual(len(out), 2)              # the late request got its pass
        self.assertFalse(os.path.exists(self.cfg.root('.update.pending')))

    def test_late_full_request_is_not_shrunk(self):          # re-review: holder ran --only ingest, pi asked for everything
        from contextlib import contextmanager
        real, calls, fired = AU.lock, [], []
        @contextmanager
        def late(cfg):
            with real(cfg):
                yield
                if not fired: fired.append(1); self.assertIsNone(AU.run(cfg, None, if_idle=True, log=lambda *a: None))
        saved = P.update; P.update = lambda c, st, log: (calls.append(st), (len(calls), {'total': {}}))[1]; AU.lock = late
        try: AU.run(self.cfg, ['ingest'], log=lambda *a: None)
        finally: P.update = saved; AU.lock = real
        self.assertEqual(calls, [['ingest'], None])                                    # second pass: every stage
        AU._leave_note(self.cfg, ['ingest']); AU._leave_note(self.cfg, ['files'])      # two requests merge
        self.assertEqual(AU._take_note(self.cfg), ['files', 'ingest'])

    def test_failed_pass_keeps_the_request(self):          # re-review: the pass serving a note fails
        AU._leave_note(self.cfg, None)                                              # a full update was asked for
        saved = P.update
        def boom(c, st, log): raise RuntimeError('LLM limit')
        P.update = boom
        try:
            with self.assertRaises(RuntimeError): AU.run(self.cfg, ['ingest'], log=lambda *a: None)
        finally: P.update = saved
        self.assertIs(AU._read(self.cfg.root('.update.pending')), None)            # still there, still "every stage"

    def test_llm_check_on_a_fresh_machine(self):           # re-review: the CLI backend ran inside a data dir not made yet
        bin_ = os.path.join(self.home, 'bin'); os.makedirs(bin_)
        open(os.path.join(bin_, 'claude'), 'w').write('#!/bin/sh\ncat >/dev/null; echo \'{"result": "{\\"ok\\": true}", "total_cost_usd": 0.0001}\'\n')
        os.chmod(os.path.join(bin_, 'claude'), 0o755)
        r = subprocess.run([sys.executable, '-m', 'agentmem', '-c', self.path, 'llm-check'], cwd=ROOT, capture_output=True, text=True, timeout=60,
                           env={**os.environ, 'HOME': self.home, 'PYTHONPATH': ROOT, 'PATH': bin_ + ':' + os.environ['PATH'], 'AGENTMEM_BACKEND': 'cli'})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout); self.assertIn('"ok": true', r.stdout)

    def test_requester_takes_over_a_finished_holder(self):
        AU._leave_note(self.cfg, ['ingest'])                                       # a note left by an earlier request
        calls = []; saved = P.update; P.update = lambda c, st, log: (calls.append(st), (1, {'total': {}}))[1]
        try: out = AU.run(self.cfg, ['ingest'], if_idle=True, log=lambda *a: None)
        finally: P.update = saved
        self.assertEqual((len(out), calls), (1, [['ingest']]))                        # --only reaches the run

    def test_plan_is_read_only(self):
        r = cli(self.home, '-c', self.path, 'update', '--plan', '--if-idle', '--only', 'ingest')
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn('new_or_changed', r.stdout)
        self.assertFalse(os.path.exists(self.cfg.root()))                                                   # nothing written, not even the folder
        self.assertNotEqual(cli(self.home, '-c', self.path, 'update', '--if-idle', '--only', 'nope').returncode, 0)

    def test_emoji_and_korean_paths(self):
        repo = os.path.join(self.home, '작업', '앱🚀'); os.makedirs(os.path.join(repo, '.git'))
        sess = os.path.join(self.home, '.pi', 'agent', 'sessions', '--x--'); os.makedirs(sess)
        lines = open(PI).read().splitlines(); h = json.loads(lines[0]); h['cwd'] = repo
        open(os.path.join(sess, '2026-03-07T09-00-00_dddddddd-0000-4000-8000-000000000004.jsonl'), 'w').write('\n'.join([json.dumps(h)] + lines[1:]) + '\n')
        self.assertEqual(cli(self.home, 'init', '--agent', 'pi').returncode, 0)
        cfg = C.load(os.path.join(self.home, '.agentmem', 'agentmem.toml'))
        self.assertEqual([(p['name'], p['match']) for p in cfg['projects']], [('앱🚀', [repo])])
        r = cli(self.home, 'update', '--plan'); self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('앱🚀', json.loads(r.stdout)['projects'])

if __name__ == '__main__':
    unittest.main()
