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

if __name__ == '__main__':
    unittest.main()
