"""Decision store schema and transcript ingest (append-only messages with an extraction watermark per session)."""
import hashlib, json, sqlite3
from ..llm import llm, now
from .. import transcripts as T

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, project TEXT, title TEXT, started_at TEXT, ended_at TEXT,
  ingested_at TEXT, raw_path TEXT, raw_hash TEXT, n_messages INTEGER, extracted_upto INTEGER DEFAULT -1);
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, session_id TEXT, seq INTEGER, role TEXT, ts TEXT, content TEXT);
CREATE INDEX IF NOT EXISTS ix_msg ON messages(session_id, seq);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, content='messages', content_rowid='id', tokenize='trigram');
CREATE TABLE IF NOT EXISTS decisions (
  decision_id TEXT PRIMARY KEY, session_id TEXT, decision TEXT, reason TEXT, alternatives TEXT,
  quote TEXT, msg_seq INTEGER, decided_at TEXT, status TEXT, superseded_by TEXT,
  valid_from TEXT, valid_to TEXT, quote_verified INTEGER, related_refs TEXT, scope TEXT, phase TEXT, step INTEGER, window_id INTEGER);
CREATE VIRTUAL TABLE IF NOT EXISTS decisions_fts USING fts5(decision_id UNINDEXED, text, tokenize='trigram');
CREATE TABLE IF NOT EXISTS links (from_type TEXT, from_id TEXT, to_type TEXT, to_id TEXT, kind TEXT, created_by TEXT, status TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS ix_links ON links(kind, from_id, to_id);
CREATE TABLE IF NOT EXISTS issues (id INTEGER PRIMARY KEY, kind TEXT, target TEXT, detail TEXT, created_at TEXT, state TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS ops_log (id INTEGER PRIMARY KEY, ts TEXT, op TEXT, target TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS windows (id INTEGER PRIMARY KEY, session_id TEXT, from_seq INTEGER, to_seq INTEGER, first_ts TEXT, step INTEGER, scope TEXT);
CREATE TABLE IF NOT EXISTS why_backfill (decision_id TEXT PRIMARY KEY, reason TEXT, reason_quote TEXT, alternatives TEXT, quotes TEXT,
  verified INTEGER, dropped INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS dedup_judged (a TEXT, b TEXT, cos REAL, ce REAL, label TEXT, PRIMARY KEY (a, b));
CREATE TABLE IF NOT EXISTS dup_of (decision_id TEXT PRIMARY KEY, canonical_id TEXT);
CREATE TABLE IF NOT EXISTS decision_files (decision_id TEXT, file TEXT, basename TEXT, source TEXT, weight INTEGER, dist INTEGER);
CREATE INDEX IF NOT EXISTS ix_df_base ON decision_files(basename);
CREATE TABLE IF NOT EXISTS runs (step INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, stages TEXT);
"""

def connect(path):
    con = sqlite3.connect(path, timeout=60, check_same_thread=False); con.executescript(SCHEMA); return con

VOTE = """다음 대화가 어느 프로젝트에 관한 것인지 하나만 골라라. 어디에도 맞지 않으면 "unknown". JSON만 출력.
{choices}
출력: {{"scope":"..."}}

{text}
"""

def condensed(msgs, cap=8000):
    out, n = [], 0
    for role, ts, c in msgs:
        s = f'[{role}] ' + c[:400 if role == 'user' else 200].replace('\n', ' ')
        out.append(s); n += len(s)
        if n > cap: break
    return '\n'.join(out)

def vote_scope(cfg, msgs):
    names = [p['name'] for p in cfg['projects']]
    choices = '\n'.join(f'- {p["name"]}: {p["description"]}' for p in cfg['projects'])
    r, _ = llm(VOTE.format(choices=choices, text=condensed(msgs)), 'scope_vote')
    return r.get('scope') if r.get('scope') in names else 'unknown'

def scope_for(cfg, t):
    """project of a session: [[projects]] match on the working directory, else scope.fallback"""
    s = T.match_project(cfg, t['cwd'])
    if s: return s, 'match'
    if cfg['scope']['fallback'] == 'llm' and t['messages']: return vote_scope(cfg, t['messages']), 'llm'
    return T.fallback_scope(cfg, t['cwd']), cfg['scope']['fallback']

def ingest(con, cfg, files, log=print, scope_of=None):
    """scope_of(path) -> project already decided by the router (per-project layout); else scope_for() here"""
    st = dict(new=0, changed=0, unchanged=0, empty=0, messages_added=0, scope_by={})
    for f in files:
        raw = open(f, 'rb').read(); h = hashlib.sha256(raw).hexdigest()
        if con.execute('SELECT 1 FROM sessions WHERE raw_path=? AND raw_hash=?', (f, h)).fetchone(): st['unchanged'] += 1; continue
        t = T.read(f); sid = t['session_id']; msgs = t['messages']
        if not msgs: st['empty'] += 1; continue
        row = con.execute('SELECT project, extracted_upto FROM sessions WHERE session_id=?', (sid,)).fetchone()
        if row: scope, how = row[0], 'kept'
        elif scope_of and scope_of(f): scope, how = scope_of(f), 'routed'
        else: scope, how = scope_for(cfg, t)
        st['scope_by'][how] = st['scope_by'].get(how, 0) + 1
        st['changed' if row else 'new'] += 1
        existing = con.execute('SELECT count(*) FROM messages WHERE session_id=?', (sid,)).fetchone()[0]
        for i, (role, ts, x) in enumerate(msgs[existing:], start=existing):     # append-only: transcripts only grow
            cur = con.execute('INSERT INTO messages(session_id,seq,role,ts,content) VALUES (?,?,?,?,?)', (sid, i, role, ts, x))
            con.execute('INSERT INTO messages_fts(rowid, content) VALUES (?,?)', (cur.lastrowid, x))
            st['messages_added'] += 1
        ts = [m[1] for m in msgs if m[1]]
        con.execute('INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (sid, scope, t['title'], min(ts) if ts else None, max(ts) if ts else None, now(), f, h, len(msgs), row[1] if row else -1))
        con.commit()
    return st
