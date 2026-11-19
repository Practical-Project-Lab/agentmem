"""First build and automatic updates.

  agentmem init --agent pi [--build] [--extension]
                                       config for pi sessions (~/.pi/agent/sessions): one [[projects]] entry per repository
                                       found in the sessions' working directories; --build runs the first update right away;
                                       --extension installs the pi extension (agentmem/integrations/agentmem-update.ts)
  agentmem update --if-idle            what the pi extension runs after a prompt / on exit: when another
                                       update is running, leave a note and return; the running one does one more pass
  agentmem watch [--interval S]        update whenever transcripts change (no hook needed; foreground loop)

Only one update runs per data dir (lock file <data>/.update.lock).
"""
import fcntl, glob, json, os, sys, time
from contextlib import contextmanager

PI_SESSIONS = '~/.pi/agent/sessions'
HOME_CONFIG = '~/.agentmem/agentmem.toml'

# ---------------------------------------------------------------- one update at a time
class Busy(Exception): pass

@contextmanager
def lock(cfg):
    path = cfg.root('.update.lock'); os.makedirs(os.path.dirname(path), exist_ok=True)
    fh = open(path, 'a+')
    try:
        try: fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise Busy(path)
        fh.seek(0); fh.truncate(); fh.write(f'{os.getpid()} {time.strftime("%Y-%m-%dT%H:%M:%S")}\n'); fh.flush()
        yield
    finally:
        try: fcntl.flock(fh, fcntl.LOCK_UN)
        finally: fh.close()

def run(cfg, stages=None, if_idle=False, log=print, max_passes=5):
    """update under the lock. if_idle: when busy, leave <data>/.update.pending and return None (the running update sees it
    and does another pass, so changes made while it ran are not missed). -> list of (step, report) per pass"""
    from . import pipeline as P
    pending = cfg.root('.update.pending')
    try:
        with lock(cfg):
            out = []
            for _ in range(max_passes):
                if os.path.exists(pending): os.remove(pending)
                out.append(P.update(cfg, stages, log))
                if not os.path.exists(pending): break
                log('changes arrived during the update: one more pass')
            return out
    except Busy:
        if not if_idle: raise
        open(pending, 'w').write(time.strftime('%Y-%m-%dT%H:%M:%S') + '\n')
        log('another update is running; it will pick these changes up')
        return None

def watch(cfg, interval=300, stages=None, log=print):
    """poll the sources every `interval` seconds; update when a transcript is new or changed"""
    from . import transcripts as T
    seen = None
    while True:
        sig = {f: (st.st_size, st.st_mtime_ns) for f in T.find(cfg) for st in [os.stat(f)]}
        if sig != seen:
            try:
                if run(cfg, stages, if_idle=True, log=log) is not None: seen = sig
            except Exception as e:                      # keep watching; the next change retries
                log(f'update failed: {type(e).__name__}: {e}')
        time.sleep(interval)

# ---------------------------------------------------------------- pi setup
def repo_root(cwd):
    """the git repository holding cwd (its top folder), else cwd itself"""
    d = cwd
    while d and d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, '.git')): return d
        d = os.path.dirname(d)
    return cwd

def pi_projects(sessions_dir):
    """[(name, root, n_sessions)] from the working directories of the pi sessions (session header cwd)"""
    from . import transcripts as T
    roots = {}
    for f in sorted(glob.glob(os.path.join(sessions_dir, '**', '*.jsonl'), recursive=True)):
        try: cwd = T.read(f)['cwd']
        except Exception: continue
        if cwd: r = repo_root(cwd.rstrip('/')); roots[r] = roots.get(r, 0) + 1
    out, used = [], set()
    for r in sorted(roots, key=lambda r: -roots[r]):
        name = os.path.basename(r) or 'root'
        if name in used: name = f'{os.path.basename(os.path.dirname(r))}__{name}'
        used.add(name); out.append((name, r, roots[r]))
    return out

def pi_config(sessions_dir=PI_SESSIONS, data_dir='data'):
    """agentmem.toml text for pi: the sessions folder as the source, one project per repository found"""
    from .cli import TEMPLATE
    sd = os.path.expanduser(sessions_dir)
    projects = pi_projects(sd) if os.path.isdir(sd) else []
    block = ''.join(f'[[projects]]                       # {n} pi sessions\nname = {json.dumps(name)}\nmatch = [{json.dumps(root)}]\n\n'
                    for name, root, n in projects)
    src = (f'[[sources]]                        # pi (badlogic/pi-mono): only the active branch of each session is read\n'
           f'path = {json.dumps(sessions_dir)}\nglob = "**/*.jsonl"\n\n')
    text = TEMPLATE.replace('dir = "data"', f'dir = {json.dumps(data_dir)}', 1)
    head, rest = text.split('\n[scope]', 1)
    return head.rstrip() + '\n\n' + src + block + '[scope]' + rest, projects

def pi_init(path, build=False, yes=False, log=print):
    if os.path.exists(path): sys.exit(f'{path} exists; not overwritten')
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    text, projects = pi_config(data_dir='data')
    open(path, 'w').write(text)
    log(f'wrote {path}: source {PI_SESSIONS}, {len(projects)} projects'
        + ''.join(f'\n  {name:<24} {root}  ({n} sessions)' for name, root, n in projects)
        + ('' if projects else f'\n  (no pi sessions in {PI_SESSIONS} yet: unmatched sessions get their folder name)'))
    return text

PI_EXTENSIONS = '~/.pi/agent/extensions'
def install_extension(log=print):
    """copy the pi extension that runs `agentmem update --if-idle` (agent_end + idle, session_shutdown) into pi"""
    import shutil
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'integrations', 'agentmem-update.ts')
    dst_dir = os.path.expanduser(PI_EXTENSIONS); os.makedirs(dst_dir, exist_ok=True)
    dst = os.path.join(dst_dir, 'agentmem-update.ts'); shutil.copy(src, dst)
    exe = shutil.which('agentmem')
    log(f'installed {dst} (restart pi). It runs `{exe or "agentmem"} update --if-idle`'
        + ('' if exe else '; agentmem is not on PATH here: set AGENTMEM_BIN for pi'))
    return dst
