"""agentmem.toml -> settings. Everything dataset-specific lives here (sources, projects, models), not in the code.

[data]      dir                          where decisions.db, episodes.db, caches and logs go
[[sources]] path, glob = "**/*.jsonl"   transcript folders (Claude Code ~/.claude/projects/<dir>, omp ~/.omp/agent/sessions, ...)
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
import os, tomllib

DEFAULT = {
    'data': {'dir': 'data'},
    'sources': [],
    'projects': [],
    'scope': {'fallback': 'cwd'},
    'llm': {'backend': 'cli', 'model': 'claude-haiku-5-5', 'judge_model': 'claude-sonnet-5-5', 'budget_usd': 10.0, 'api_cap_usd': 30.0,
            'api_keys_file': None, 'force_model': None, 'effort': None, 'max_retries': 4, 'timeout_s': 600},
    'episodes': {'summaries': True},
    'dense': {'enabled': 'auto', 'models_dir': 'models'},
    'server': {'host': '127.0.0.1', 'port': 8765, 'log': True},
}

class Config(dict):
    path = None
    def p(self, *parts):
        """path inside the data dir"""
        return os.path.join(self['data']['dir'], *parts)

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
    names = set()
    for pr in c['projects']:
        if not pr.get('name'): raise ValueError('[[projects]] needs name')
        if pr['name'] in names: raise ValueError(f'duplicate project {pr["name"]}')
        names.add(pr['name']); pr.setdefault('description', ''); pr.setdefault('match', [])
        pr['match'] = [os.path.expanduser(m) for m in ([pr['match']] if isinstance(pr['match'], str) else pr['match'])]
    if c['scope']['fallback'] not in ('cwd', 'llm', 'unknown'): raise ValueError('scope.fallback must be cwd | llm | unknown')
    if c['scope']['fallback'] == 'llm' and not c['projects']: raise ValueError('scope.fallback = "llm" needs [[projects]] with descriptions')
    os.makedirs(c['data']['dir'], exist_ok=True)
    return c

def setup_llm(c):
    from . import llm
    L = c['llm']
    kf = L.get('api_keys_file')
    if kf and not os.path.isabs(os.path.expanduser(kf)): kf = os.path.join(os.path.dirname(c.path) if c.path else os.getcwd(), kf)
    if L.get('effort') not in (None, 'low', 'medium', 'high', 'xhigh', 'max'): raise ValueError('llm.effort must be low | medium | high | xhigh | max')
    llm.configure(backend=L['backend'], model=L['model'], judge_model=L['judge_model'], budget=float(L['budget_usd']),
                  api_cap=float(L['api_cap_usd']), data_dir=c['data']['dir'], api_keys_file=kf and os.path.expanduser(kf),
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
