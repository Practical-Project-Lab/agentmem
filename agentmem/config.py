"""agentmem.toml -> settings. Everything dataset-specific lives here (sources, projects, models), not in the code.

[data]      dir                          root of the data; layout decides what goes where
            layout = "per_project"       (default) one folder per project: <dir>/<project>/{decisions.db, episodes.db,
                                         dense.pt}; shared files stay in <dir>: routes.json (session -> project),
                                         llm_calls.jsonl, api_ledger.jsonl, query_log.jsonl
                   | "single"            everything in <dir> (stores built before per-project folders)
[[sources]] path, glob = "**/*.jsonl"   transcript folders (Claude Code ~/.claude/projects/<dir>, omp ~/.omp/agent/sessions, ...)
            project = "<name>"           (optional) every transcript here belongs to this project, whatever its cwd
                                         (needed for transcripts that do not record one: Entire compact transcripts)
[[projects]] name, description, match   scope rules: a session belongs to the first project whose `match` entry is a prefix
                                         of the session's working directory (or a substring of it, if it has no leading "/")
[scope]     fallback = "cwd" | "llm" | "unknown"
            cwd     : unmatched sessions get the last folder name of their working directory
            llm     : unmatched sessions are assigned by an LLM vote among [[projects]] (needs descriptions)
            unknown : unmatched sessions get scope "unknown"
[llm]       backend, model, judge_model, budget_usd, api_cap_usd; api backend: api_keys_file, force_model, effort,
            max_retries, timeout_s
[dense]     enabled = true | false | "auto", models_dir
[server]    host, port, log
"""
import copy, os, re, tomllib

DEFAULT = {
    'data': {'dir': 'data', 'layout': 'per_project'},
    'sources': [],
    'projects': [],
    'scope': {'fallback': 'cwd'},
    'llm': {'backend': 'cli', 'model': 'claude-haiku-5-5', 'judge_model': 'claude-sonnet-5-5', 'budget_usd': 10.0, 'api_cap_usd': 30.0,
            'api_keys_file': None, 'force_model': None, 'effort': None, 'max_retries': 4, 'timeout_s': 600},
    'episodes': {'summaries': 'lazy'},
    'dense': {'enabled': 'auto', 'models_dir': 'models'},
    'server': {'host': '127.0.0.1', 'port': 8765, 'log': True},
}

def legacy_folder(name):
    """folder names before the collision fix: owner/repo -> owner__repo, anything unsafe -> _ (not one-to-one:
    owner__repo and "a b" / a_b got the same folders as owner/repo and a_b)"""
    return re.sub(r'[^\w.\-]+', '_', (name or 'unknown').replace('/', '__')).strip('._') or 'unknown'

def folder(name):
    """project name -> folder name, one-to-one even on case-insensitive file systems (macOS, Windows). A name whose
    readable form maps back to it and is plain lower-case ASCII keeps it (owner/repo -> owner__repo, todoapp ->
    todoapp); any other name gets a hash of the exact name (owner__repo -> owner__repo~1a2b3c4d, Demo -> Demo~...,
    "a b" -> a_b~...). Readable folders never contain "~", so the two kinds cannot collide either."""
    import hashlib
    name = name or 'unknown'; base = legacy_folder(name)
    if base.isascii() and base == base.lower() and base.replace('__', '/') == name: return base
    return f"{base}~{hashlib.sha256(name.encode()).hexdigest()[:8]}"

def _projects_in(path):
    """project names the stores in a folder actually hold (decisions: sessions.project, episodes: sessions.repo_id)"""
    import sqlite3
    out = set()
    for db, q in (('decisions.db', 'SELECT DISTINCT project FROM sessions'), ('episodes.db', 'SELECT DISTINCT repo_id FROM sessions')):
        f = os.path.join(path, db)
        if not os.path.exists(f): continue
        con = sqlite3.connect(f, timeout=30)          # not mode=ro: a read-only open of a store being created breaks its writer
        try: out |= {n for (n,) in con.execute(q) if n}
        except sqlite3.Error: pass
        finally: con.close()
    return out

_HOLDS = {}                            # folder -> (mtimes, project names): stores() runs on every server refresh

def holds(path):
    sig = tuple(os.stat(f).st_mtime_ns if os.path.exists(f) else 0
                for f in (os.path.join(path, x) for x in ('decisions.db', 'decisions.db-wal', 'episodes.db', 'episodes.db-wal')))
    if _HOLDS.get(path, (None,))[0] != sig: _HOLDS[path] = (sig, _projects_in(path))
    return _HOLDS[path][1]

class Config(dict):
    path = None
    project = None                     # set on a per-project view (for_project)
    def p(self, *parts):
        """path inside the data dir (the project's folder on a per-project view)"""
        return os.path.join(self['data']['dir'], *parts)
    def root(self, *parts):
        """path inside the root data dir (shared files)"""
        return os.path.join(self['data'].get('root') or self['data']['dir'], *parts)
    @property
    def per_project(self): return self['data']['layout'] == 'per_project'
    def for_project(self, name, d=None):
        """view of the config whose data dir is the project's folder (same object for layout = single).
        d: the folder that holds it now, when that is not folder(name) yet (a store migrate_folders has not moved)"""
        if not self.per_project: return self
        c = Config(copy.deepcopy(dict(self))); c.path = self.path; c.project = name
        c['data']['root'] = self.root(); c['data']['dir'] = self.root(d or folder(name))   # created on first write
        return c
    def known(self):
        """project names: [[projects]] and every name routes.json assigned"""
        names = [p['name'] for p in self['projects']]
        routes = self.root('routes.json')
        if os.path.exists(routes):
            import json
            names += [n for n in json.load(open(routes)).values() if n]
        return list(dict.fromkeys(names))
    def _folders(self):
        root = self.root()
        return [d for d in (sorted(os.listdir(root)) if os.path.isdir(root) else [])
                if not d.startswith('_') and (os.path.exists(self.root(d, 'decisions.db')) or os.path.exists(self.root(d, 'episodes.db')))]
    def migrate_folders(self, log=print):
        """stores in folders that are not folder(project) (the names before the collision fix): a folder holding one
        project moves to its folder; a folder holding several projects (two names that collided wrote into it) goes
        to _mixed/ and is split into one store per project, as `agentmem split` does. -> folders that were split"""
        if not self.per_project: return []
        import time
        mixed = []
        for d in self._folders():
            ps = holds(self.root(d))
            if len(ps) == 1:
                n = next(iter(ps)); new = folder(n)
                if new == d: continue
                if os.path.exists(self.root(new)) and not os.path.samefile(self.root(new), self.root(d)):
                    log(f'warning: {self.root(d)} holds project {n!r} but {self.root(new)} exists too; left as is'); continue
                os.rename(self.root(d), self.root(new)); log(f'moved {self.root(d)} -> {self.root(new)} (project {n!r})')
            elif len(ps) > 1:
                busy = [folder(n) for n in ps if os.path.exists(self.root(folder(n))) and not os.path.samefile(self.root(folder(n)), self.root(d))]
                if busy: log(f'warning: {self.root(d)} holds several projects ({", ".join(sorted(ps))}) and {", ".join(busy)} exist; '
                             'it is not served until they are merged by hand'); continue
                q = self.root('_mixed', f'{d}-{time.strftime("%Y%m%dT%H%M%S")}'); os.makedirs(os.path.dirname(q), exist_ok=True)
                os.rename(self.root(d), q)
                from .pipeline import split_store
                split_store(self, os.path.join(q, 'decisions.db'), os.path.join(q, 'episodes.db'), log)
                log(f'{self.root(d)} held {len(ps)} projects ({", ".join(sorted(ps))}): split into one folder each, original kept in {q}')
                mixed.append(d)
        return mixed
    def stores(self):
        """{project name: per-project config} for every folder that holds one project's store; layout single ->
        {'': self}. A folder that holds several projects (written before the collision fix) is not served: its search
        results would mix projects. `agentmem update` splits it (migrate_folders)."""
        if not self.per_project: return {'': self}
        names = {folder(n): n for n in self.known()}
        out = {}
        for d in self._folders():
            ps = holds(self.root(d))
            if len(ps) > 1: continue
            name = next(iter(ps)) if ps else names.get(d, d)
            if name in out and folder(name) != d: continue          # the migrated folder wins over a leftover
            out[name] = self.for_project(name, d)
        return out
    def legacy_single(self):
        """per_project layout configured, but the root still holds a single-layout store"""
        return self.per_project and os.path.exists(self.root('decisions.db'))

def load(path='agentmem.toml'):
    raw = {}
    if path and os.path.exists(path):
        with open(path, 'rb') as f: raw = tomllib.load(f)
    elif path != 'agentmem.toml':
        raise FileNotFoundError(path)
    c = Config({k: (dict(v, **raw.get(k, {})) if isinstance(v, dict) else raw.get(k, v)) for k, v in DEFAULT.items()})
    c.path = os.path.abspath(path) if path and os.path.exists(path) else None
    base = os.path.dirname(c.path) if c.path else os.getcwd()
    rel = lambda x: x if os.path.isabs(os.path.expanduser(x)) else os.path.join(base, x)
    c['data']['dir'] = os.path.abspath(os.path.expanduser(rel(c['data']['dir'])))
    c['dense']['models_dir'] = os.path.abspath(os.path.expanduser(rel(c['dense']['models_dir'])))
    for s in c['sources']:
        if 'path' not in s: raise ValueError('[[sources]] needs path')
        s['path'] = os.path.abspath(os.path.expanduser(rel(s['path']))); s.setdefault('glob', '**/*.jsonl')
        if 'project' in s and (not isinstance(s['project'], str) or not s['project'].strip()): raise ValueError('[[sources]] project must be a project name')
    names = set()
    for pr in c['projects']:
        if not pr.get('name'): raise ValueError('[[projects]] needs name')
        if pr['name'] in names: raise ValueError(f'duplicate project {pr["name"]}')
        names.add(pr['name']); pr.setdefault('description', ''); pr.setdefault('match', [])
        pr['match'] = [os.path.expanduser(m) for m in ([pr['match']] if isinstance(pr['match'], str) else pr['match'])]
    if c['episodes']['summaries'] not in (True, False, 'lazy'): raise ValueError('episodes.summaries must be true | false | "lazy"')
    if c['data']['layout'] not in ('per_project', 'single'): raise ValueError('data.layout must be per_project | single')
    if c['scope']['fallback'] not in ('cwd', 'llm', 'unknown'): raise ValueError('scope.fallback must be cwd | llm | unknown')
    if c['scope']['fallback'] == 'llm' and not c['projects']: raise ValueError('scope.fallback = "llm" needs [[projects]] with descriptions')
    return c                           # folders are created on the first write (stores, logs, routes)

def setup_llm(c):
    from . import llm
    L = c['llm']
    kf = L.get('api_keys_file')
    if kf and not os.path.isabs(os.path.expanduser(kf)): kf = os.path.join(os.path.dirname(c.path) if c.path else os.getcwd(), kf)
    if L.get('effort') not in (None, 'low', 'medium', 'high', 'xhigh', 'max'): raise ValueError('llm.effort must be low | medium | high | xhigh | max')
    llm.configure(backend=L['backend'], model=L['model'], judge_model=L['judge_model'], budget=float(L['budget_usd']),
                  api_cap=float(L['api_cap_usd']), data_dir=c.root(), api_keys_file=kf and os.path.expanduser(kf),
                  force_model=L.get('force_model') or None, effort=L.get('effort'), max_retries=int(L['max_retries']),
                  timeout=float(L['timeout_s']))

def setup_dense(c):
    """returns the dense module when enabled and importable, else None"""
    want = c['dense']['enabled']
    if want is False: return None
    from . import dense
    dense.MODELS_DIR = c['dense']['models_dir']
    if not dense.available():
        if want is True: raise RuntimeError('dense.enabled = true but torch / sentence-transformers are not installed (pip install "agentmem[dense]")')
        return None
    return dense
