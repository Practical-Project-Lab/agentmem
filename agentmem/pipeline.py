"""One lifecycle run (`agentmem update`). Every stage is incremental and safe to re-run after a stop:
watermarks (extraction), judged-pair tables (dedup), done-lists (why), content hashes (ingest).

  1 ingest     transcripts -> decision store sessions/messages (scope from [[projects]] rules)          no LLM*
  2 episodes   transcripts -> episode store (L1 summaries + category when episodes.summaries = true)     LLM
  3 extract    new messages -> decisions with verbatim quotes, in global time order                     LLM
  4 compete    extractor links confirmed first; then active decisions of a scope that answer the same       LLM
               question differently -> supersede links (or a conflict issue for a human)
  5 confirm    pending supersede links judged pair by pair (+ time order); stale conflicts closed          LLM
  6 dedup      near-duplicate decisions merged into clusters (needs dense)                               LLM
  7 why        reason / rejected alternatives backfilled from the source conversation (quote-checked)    LLM
  8 files      decision <-> file links (edits in the decision's episode, mentions)                       no LLM
  9 index      dense embeddings for decisions and episodes (so `serve` starts fast)                      no LLM
  * scope.fallback = "llm" votes once per new session.
"""
import json, os, sqlite3, time
from . import episode_store as ES, transcripts as T
from .decisions import store as DS, extract as EX, supersede as SU, dedup as DD, why as WY, files as FL
from .llm import SPENT, now

STAGES = ['ingest', 'episodes', 'extract', 'compete', 'confirm', 'dedup', 'why', 'files', 'index']

def plan(cfg):
    """no LLM, no writes: what an update would process"""
    files = T.find(cfg); dpath = cfg.p('decisions.db')
    con = sqlite3.connect(dpath) if os.path.exists(dpath) else None
    have = dict(con.execute('SELECT raw_path, raw_hash FROM sessions')) if con else {}
    import hashlib
    changed = [f for f in files if have.get(f) != hashlib.sha256(open(f, 'rb').read()).hexdigest()]
    chars = wins = 0
    for f in changed:                                 # windows never span sessions
        t = T.read(f); done = con.execute('SELECT count(*) FROM messages WHERE session_id=?', (t['session_id'],)).fetchone()[0] if con else 0
        c = sum(min(len(m[2]), 2500) + 40 for m in t['messages'][done:]); chars += c; wins += -(-c // 45_000)
    return {'transcripts': len(files), 'new_or_changed': len(changed), 'new_text_chars': chars,
            'extract_windows_approx': wins, 'sources': [s['path'] for s in cfg['sources']]}

def update(cfg, stages=None, log=print):
    from .config import setup_dense
    stages = stages or STAGES
    con = DS.connect(cfg.p('decisions.db')); econ = ES.connect(cfg.p('episodes.db'))
    step = (con.execute('SELECT max(step) FROM runs').fetchone()[0] or 0) + 1
    con.execute('INSERT INTO runs VALUES (?,?,?,?)', (step, now(), None, '{}')); con.commit()
    R, t0, spent0 = {}, time.time(), SPENT[0]
    D = setup_dense(cfg) if any(s in stages for s in ('compete', 'dedup', 'index')) else None
    files = T.find(cfg)
    log(f'step {step}: {len(files)} transcripts, stages {",".join(stages)}, dense={"on" if D else "off"}')
    def stage(name, fn):
        if name not in stages: return
        s0, c0 = time.time(), SPENT[0]
        log(f'[{name}] ...')
        R[name] = fn(); R[name] = dict(R[name], secs=round(time.time() - s0), cost_usd=round(SPENT[0] - c0, 4))
        log(f'[{name}] {json.dumps(R[name], ensure_ascii=False)}')
        con.execute('UPDATE runs SET stages=? WHERE step=?', (json.dumps(R, ensure_ascii=False), step)); con.commit()
    stage('ingest', lambda: DS.ingest(con, cfg, files, log))
    scope_by_path = dict(con.execute('SELECT raw_path, project FROM sessions'))
    stage('episodes', lambda: ES.ingest(econ, files, scope_by_path.get, cfg['episodes']['summaries'], log=log))
    stage('extract', lambda: EX.extract(con, step, log=log))
    dec_idx = (lambda: D.Index(cfg.p('dense.pt'), 'decisions').sync(D.decision_rows(con), log=log)) if D else (lambda: None)
    def compete():
        pre = SU.confirm(con, step)                   # extractor links first, so replaced decisions are not compared again
        return dict(SU.competing(con, step, D, dec_idx()), confirmed_before=pre['confirmed'])
    stage('compete', compete)
    stage('confirm', lambda: SU.confirm(con, step))
    stage('dedup', lambda: DD.run(con, D, cfg.p('dense.pt')))
    stage('why', lambda: WY.run(con, log=log))
    stage('files', lambda: FL.build(con, econ))
    def index():
        if D is None: return {'skipped': 'dense retrieval not available'}
        a = D.Index(cfg.p('dense.pt'), 'decisions').sync(D.decision_rows(con), log=log)
        b = D.Index(cfg.p('dense.pt'), 'episodes').sync(D.episode_rows(econ), log=log)
        return {'decisions': len(a.ids), 'episodes': len(b.ids)}
    stage('index', index)
    R['total'] = {'secs': round(time.time() - t0), 'cost_usd': round(SPENT[0] - spent0, 4)}
    con.execute('UPDATE runs SET finished_at=?, stages=? WHERE step=?', (now(), json.dumps(R, ensure_ascii=False), step)); con.commit()
    return step, R

def status(cfg):
    out = {'data_dir': cfg['data']['dir']}
    if os.path.exists(cfg.p('decisions.db')):
        con = sqlite3.connect(cfg.p('decisions.db'))
        out['decisions'] = dict(con.execute('SELECT status, count(*) FROM decisions GROUP BY status').fetchall())
        out['by_scope'] = dict(con.execute("SELECT scope, count(*) FROM decisions WHERE status='active' GROUP BY scope").fetchall())
        out['sessions'] = con.execute('SELECT count(*) FROM sessions').fetchone()[0]
        out['open_conflicts'] = con.execute("SELECT count(*) FROM issues WHERE state='open'").fetchone()[0]
        out['duplicate_clusters'] = con.execute('SELECT count(DISTINCT canonical_id) FROM dup_of').fetchone()[0]
        last = con.execute('SELECT step, started_at, finished_at, stages FROM runs ORDER BY step DESC LIMIT 1').fetchone()
        if last: out['last_run'] = {'step': last[0], 'started_at': last[1], 'finished_at': last[2], 'total': json.loads(last[3]).get('total')}
    if os.path.exists(cfg.p('episodes.db')): out['episodes'] = ES.stats(ES.connect(cfg.p('episodes.db')))
    return out
