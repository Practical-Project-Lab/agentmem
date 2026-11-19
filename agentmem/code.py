"""Decisions against the project's git history (stage `commits`, no LLM).

A decision made in a transcript says what was agreed; this checks whether the code edits made for it reached a commit,
and whether they are still in the code now. A person may have edited the file by hand, rewritten it later, or never
committed it: the transcript alone cannot tell.

repository : [[projects]] repo = "~/work/myapp" (a local git checkout), else the first absolute `match` entry that is a
             git repository. rev = "HEAD" by default ([[projects]] rev).
signature  : the lines the agent's edits added (Edit new_string / Write content / patch "+" lines) that were not in the
             replaced text, stripped, at least 8 characters, at most 30 per file
landed     : the first commit at or after the edit (-1 h .. +30 days) that touches the file and whose added lines contain a
             signature line
in_head    : share of signature lines present in the file at `rev`: yes (>= 1/2) | partial | no | gone (file deleted)
             | unknown (no repository, no edit, or path not found in the repository). A file renamed or moved since
             (git rename detection) is followed to its current path (head_file).
File paths in transcripts are absolute on the machine where the agent ran; they map to the repository by the repo
root prefix, else by the longest path suffix that matches a tracked file.

tables (decisions.db): commits, commit_files, decision_code, code_state
"""
import json, os, re, subprocess

SCHEMA = """
CREATE TABLE IF NOT EXISTS commits (sha TEXT PRIMARY KEY, ts TEXT, author TEXT, subject TEXT);
CREATE TABLE IF NOT EXISTS commit_files (sha TEXT, file TEXT, added INTEGER, deleted INTEGER, PRIMARY KEY (sha, file));
CREATE INDEX IF NOT EXISTS commit_files_file ON commit_files(file);
CREATE TABLE IF NOT EXISTS decision_code (decision_id TEXT, file TEXT, edit_ts TEXT, signature TEXT, landed_sha TEXT,
  in_head TEXT, head_sha TEXT, checked_at TEXT, head_file TEXT, PRIMARY KEY (decision_id, file));
CREATE TABLE IF NOT EXISTS code_state (key TEXT PRIMARY KEY, value TEXT);
"""
LAND_BEFORE_S, LAND_AFTER_S = 3600, 30 * 86400
MIN_LINE, MAX_SIG = 8, 30

def ensure(con): con.executescript(SCHEMA)

def git(repo, *args, check=True):
    try: r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, errors='replace')
    except FileNotFoundError:
        if check: raise RuntimeError('git is not installed')
        return None
    if check and r.returncode: raise RuntimeError(f'git {" ".join(args[:2])}: {r.stderr.strip()[:200]}')
    return r.stdout if r.returncode == 0 else None

def repo_of(cfg):
    """the project's local git checkout, or None"""
    pr = next((p for p in cfg['projects'] if p['name'] == cfg.project), None) if getattr(cfg, 'project', None) else None
    cands = ([pr['repo']] if pr and pr.get('repo') else []) + ([m for m in pr['match'] if m.startswith('/')] if pr else [])
    if not pr and len(cfg['projects']) == 1: cands += [cfg['projects'][0].get('repo') or ''] + [m for m in cfg['projects'][0]['match'] if m.startswith('/')]
    for c in cands:
        c = os.path.expanduser(c or '')
        if c and os.path.isdir(c):
            top = git(c, 'rev-parse', '--show-toplevel', check=False)
            if top: return top.strip()
    return None

def rev_of(cfg):
    pr = next((p for p in cfg['projects'] if p['name'] == getattr(cfg, 'project', None)), None)
    return (pr or {}).get('rev') or 'HEAD'

# ---------------------------------------------------------------- commits
def sync_commits(con, repo, rev):
    """commits reachable from rev (new ones only) with their changed files"""
    have = {s for (s,) in con.execute('SELECT sha FROM commits')}
    out = git(repo, 'log', rev, '--no-merges', '--format=\x1e%H\x1f%aI\x1f%an\x1f%s', '--numstat')
    n = 0
    for block in out.split('\x1e')[1:]:
        head, _, rest = block.partition('\n')
        sha, ts, author, subject = (head.split('\x1f') + ['', '', ''])[:4]
        if sha in have: continue
        con.execute('INSERT OR IGNORE INTO commits VALUES (?,?,?,?)', (sha, ts, author, subject)); n += 1
        for line in rest.splitlines():
            parts = line.split('\t')
            if len(parts) == 3:
                a, d, f = parts
                if ' => ' in f: f = re.sub(r'\{[^}]*=> ([^}]*)\}', r'\1', f).split(' => ')[-1]
                con.execute('INSERT OR IGNORE INTO commit_files VALUES (?,?,?,?)', (sha, f, int(a) if a.isdigit() else None, int(d) if d.isdigit() else None))
    return n

# ---------------------------------------------------------------- what the agent's edits added
def _lines(t): return [l.strip() for l in (t or '').splitlines() if len(l.strip()) >= MIN_LINE]

def added_lines(tool, inp):
    """signature lines of one edit tool call"""
    if not isinstance(inp, dict): return []
    t = tool.lower()
    if t in ('write',): return _lines(inp.get('content'))
    if t in ('edit',):
        new = inp.get('new_string', inp.get('newText')); old = set(_lines(inp.get('old_string', inp.get('oldText'))))
        out = [l for l in _lines(new) if l not in old]
        if not out and new and len(new.strip()) >= MIN_LINE and '\n' not in new.strip(): out = [new.strip()]   # in-line change
        return out
    if t == 'multiedit':
        return [l for e in inp.get('edits') or [] for l in added_lines('edit', e)]
    if t == 'apply_patch':
        return [l[1:].strip() for l in str(inp.get('patch') or inp.get('input') or '').splitlines()
                if l.startswith('+') and not l.startswith('+++') and len(l[1:].strip()) >= MIN_LINE]
    return []

def decision_edits(con, econ):
    """{decision_id: {file: (first edit ts, [signature lines])}} from edits made after the decision in its episode"""
    out = {}
    for did, sid, at in con.execute("SELECT decision_id, session_id, decided_at FROM decisions WHERE status='active' AND decided_at IS NOT NULL"):
        ep = econ.execute('SELECT episode_id FROM episodes WHERE session_id=? AND t_start<=? ORDER BY t_start DESC LIMIT 1', (sid, at)).fetchone()
        if not ep: continue
        rows = econ.execute("""SELECT m.file, m.ts, t.tool, t.input FROM modifications m JOIN tool_calls t ON t.episode_id=m.episode_id AND t.seq=m.seq
                               WHERE m.episode_id=? AND m.kind IN ('edit','write') AND m.outcome='applied' AND m.file IS NOT NULL
                               AND coalesce(m.ts,'')>=? ORDER BY m.idx""", (ep[0], at)).fetchall()
        for f, ts, tool, inp in rows:
            try: sig = added_lines(tool, json.loads(inp))
            except Exception: sig = []
            if not sig: continue
            cur = out.setdefault(did, {}).setdefault(f, [ts, []])
            cur[1] += [l for l in sig if l not in cur[1]]
    return {d: {f: (v[0], v[1][:MAX_SIG]) for f, v in fs.items()} for d, fs in out.items()}

# ---------------------------------------------------------------- path mapping
def map_path(path, repo, tracked):
    """absolute transcript path -> repository path, or None"""
    p = path.replace('\\', '/')
    if p.startswith(repo.rstrip('/') + '/'):
        rel = p[len(repo.rstrip('/')) + 1:]
        if rel in tracked: return rel
    parts = p.strip('/').split('/')
    for k in range(len(parts)):                 # longest suffix first
        rel = '/'.join(parts[k:])
        if rel in tracked: return rel
    return None

_RENAMES = {}
def follow(repo, rel, head, since=None):
    """current path of rel at head, following renames / moves after `since` (a commit); None when deleted.
    Rename detection needs both paths in one diff, so the history since `since` is read once without a pathspec."""
    key = (repo, head, since)
    if key not in _RENAMES:
        out = git(repo, 'log', '--reverse', '-M', '--format=', '--name-status', '--diff-filter=RD',
                  f'{since}..{head}' if since else head, check=False) or ''
        _RENAMES[key] = [l.split('\t') for l in out.splitlines() if l.strip()]
    for parts in _RENAMES[key]:
        if parts[0].startswith('R') and len(parts) == 3 and parts[1] == rel: rel = parts[2]
        elif parts[0] == 'D' and len(parts) == 2 and parts[1] == rel: return None
    return rel if git(repo, 'cat-file', '-e', f'{head}:{rel}', check=False) is not None else None

def _ts(s):
    from datetime import datetime
    try: return datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
    except Exception: return None

# ---------------------------------------------------------------- the stage
def run(con, econ, cfg, log=print, now=None):
    ensure(con)
    repo = repo_of(cfg)
    if not repo: return {'skipped': 'no git repository for this project ([[projects]] repo = "...")'}
    rev = rev_of(cfg)
    head = (git(repo, 'rev-parse', rev, check=False) or '').strip()
    if not head: return {'skipped': f'{rev} not found in {repo}'}
    new_commits = sync_commits(con, repo, rev)
    tracked = set((git(repo, 'ls-files', '-z', check=False) or '').split('\0')) - {''}
    tracked |= {f for (f,) in con.execute('SELECT DISTINCT file FROM commit_files')}      # files deleted since
    edits = decision_edits(con, econ)
    known = {(d, f): (sha, hs) for d, f, sha, hs in con.execute('SELECT decision_id, file, landed_sha, head_sha FROM decision_code')}
    head_cache, show_cache = {}, {}
    def at_head(rel):
        if rel not in head_cache: head_cache[rel] = git(repo, 'show', f'{head}:{rel}', check=False)
        return head_cache[rel]
    def added_in(sha, rel):
        if (sha, rel) not in show_cache:
            d = git(repo, 'show', '--format=', '-U0', sha, '--', rel, check=False) or ''
            show_cache[sha, rel] = [l[1:].strip() for l in d.splitlines() if l.startswith('+') and not l.startswith('+++')]
        return show_cache[sha, rel]
    st = {'repo': repo, 'head': head[:12], 'new_commits': new_commits, 'decisions_with_edits': len(edits), 'landed': 0,
          'in_head': {}, 'unmapped_files': 0}
    stamp = now or __import__('time').strftime('%Y-%m-%dT%H:%M:%SZ', __import__('time').gmtime())
    for did, files in edits.items():
        for f, (ets, sig) in files.items():
            rel = map_path(f, repo, tracked)
            landed, hs = known.get((did, f), (None, None))
            cur = None
            if rel is None:
                st['unmapped_files'] += 1; state = 'unknown'
            else:
                if not landed:
                    t0 = _ts(ets)
                    for sha, cts in con.execute('SELECT c.sha, c.ts FROM commits c JOIN commit_files cf USING(sha) WHERE cf.file=? ORDER BY c.ts', (rel,)):
                        t = _ts(cts)
                        if t0 is not None and t is not None and not (t0 - LAND_BEFORE_S <= t <= t0 + LAND_AFTER_S): continue
                        got = added_in(sha, rel)
                        if any(s in a for s in sig for a in got): landed = sha; break
                text, cur = at_head(rel), rel
                if text is None:
                    cur = follow(repo, rel, head, landed)
                    text = at_head(cur) if cur else None
                if text is None: state = 'gone'
                else:
                    hit = sum(1 for s in sig if s in text)
                    state = 'yes' if hit * 2 >= len(sig) else 'partial' if hit else 'no'
            st['landed'] += bool(landed); st['in_head'][state] = st['in_head'].get(state, 0) + 1
            con.execute('INSERT OR REPLACE INTO decision_code VALUES (?,?,?,?,?,?,?,?,?)',
                        (did, f, ets, json.dumps(sig, ensure_ascii=False), landed, state, head, stamp, cur if rel else None))
    con.execute("INSERT OR REPLACE INTO code_state VALUES ('head', ?)", (head,))
    con.execute("INSERT OR REPLACE INTO code_state VALUES ('repo', ?)", (repo,))
    con.commit()
    return st

# ---------------------------------------------------------------- read side
ORDER = {'yes': 0, 'partial': 1, 'no': 2, 'gone': 3, 'unknown': 4}

def code_of(con, did):
    """the decision's code status for the API: {in_head, head, files: [{file, repo_path (now), landed: {sha, ts, subject} | None, in_head}]}"""
    try: rows = con.execute('SELECT file, landed_sha, in_head, head_sha, head_file FROM decision_code WHERE decision_id=? ORDER BY file', (did,)).fetchall()
    except Exception: rows = []
    if not rows: return {'in_head': 'unknown', 'head': None, 'files': []}
    files = []
    for f, sha, state, head, hf in rows:
        c = con.execute('SELECT sha, ts, subject FROM commits WHERE sha=?', (sha,)).fetchone() if sha else None
        files.append({'file': f, 'repo_path': hf, 'landed': {'sha': c[0], 'ts': c[1], 'subject': c[2]} if c else None, 'in_head': state})
    known = [x['in_head'] for x in files if x['in_head'] != 'unknown']
    overall = 'unknown' if not known else ('yes' if all(s == 'yes' for s in known) else 'no' if all(s in ('no', 'gone') for s in known) else 'partial')
    return {'in_head': overall, 'head': rows[0][3], 'files': files}
