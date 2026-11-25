"""Episode store: SQLite tables for episodes built by episodes.py, plus the queries the server needs.

tables : sessions, episodes, tool_calls (L3), modifications, episodes_fts (FTS5 trigram, BM25), ingest_state
(stores built before the AST removal are migrated on connect: the ast table and the symbols column are dropped)
ingest(): transcripts whose content hash changed are rebuilt (a session that grew is replaced as a whole).
"""
import os, base64, json, sqlite3, time
from concurrent.futures import ThreadPoolExecutor

from . import episodes as EP
from .mask import MASK_VERSION, leaked, mask, mask_json, scrub

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (session_id TEXT PRIMARY KEY, agent TEXT, repo_id TEXT, transcript_path TEXT,
  t_start TEXT, t_end TEXT, episodes INTEGER, compactions TEXT, model_changes TEXT, ingested_at TEXT);
CREATE TABLE IF NOT EXISTS episodes (episode_id TEXT PRIMARY KEY, session_id TEXT, n INTEGER, repo_id TEXT, project_path TEXT,
  agent TEXT, model TEXT, t_start TEXT, t_end TEXT, category TEXT, request TEXT, final_reply TEXT, summary TEXT,
  files TEXT, tools TEXT, body TEXT, ingested_at TEXT);
CREATE INDEX IF NOT EXISTS ep_time ON episodes(t_start);
CREATE INDEX IF NOT EXISTS ep_session ON episodes(session_id);
CREATE TABLE IF NOT EXISTS tool_calls (episode_id TEXT, idx INTEGER, seq INTEGER, ts TEXT, tool TEXT, is_mcp INTEGER,
  input TEXT, input_truncated INTEGER, input_truncated_fields TEXT, is_error INTEGER, content TEXT, content_truncated INTEGER,
  PRIMARY KEY (episode_id, idx));
CREATE TABLE IF NOT EXISTS modifications (episode_id TEXT, idx INTEGER, seq INTEGER, ts TEXT, kind TEXT, file TEXT, command TEXT,
  attempt INTEGER, outcome TEXT, error TEXT, PRIMARY KEY (episode_id, idx));
CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(episode_id UNINDEXED, request, final_reply, summary, files, tools,
  tokenize='trigram');
CREATE TABLE IF NOT EXISTS ingest_state (transcript_path TEXT PRIMARY KEY, raw_hash TEXT, session_id TEXT, ingested_at TEXT);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

def connect(path):
    if os.path.dirname(path): os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False, timeout=30)
    if 'symbols' in [r[1] for r in con.execute('PRAGMA table_info(episodes)')]: _migrate_no_ast(con)
    con.executescript(SCHEMA); remask(con); return con

def remask(con):
    """stores masked with older rules (agentmem/mask.py MASK_VERSION) are masked again. A session whose transcript is
    still there is rebuilt from it (older rules may have hidden only part of a secret: "password: hunter 2 fake" kept
    "2 fake", which masking the stored text cannot find), keeping its LLM summaries and categories; the pieces the
    older rules left visible are then scrubbed from the summaries too. Other sessions are masked in place.
    -> True when it ran"""
    r = con.execute("SELECT value FROM meta WHERE key='mask_version'").fetchone()
    if r and int(r[0]) >= MASK_VERSION: return False
    pieces, rebuilt = set(), set()
    for sid, path, repo in con.execute('SELECT session_id, transcript_path, repo_id FROM sessions').fetchall():
        if not (path and os.path.isfile(path)): continue
        try: out = EP.build(path, repo, with_session=True); raw = {e['episode_id']: e for e in EP.build(path, repo, masked=False)}
        except Exception: continue
        if out['session']['session_id'] != sid: continue
        old = {eid: (req, rep, summ, json.loads(body)) for eid, req, rep, summ, body in
               con.execute('SELECT episode_id, request, final_reply, summary, body FROM episodes WHERE session_id=?', (sid,))}
        for e in out['episodes']:
            eid = e['episode_id']; o = old.get(eid); w = raw.get(eid)
            if o is None: continue
            if w:
                L1 = w['messages']['L1']; pieces.update(leaked(o[0] or '', L1['request'] or '')); pieces.update(leaked(o[1] or '', L1['final_reply'] or ''))
                items = w['messages']['L3']['items']
                for idx, inp, content in con.execute('SELECT idx, input, content FROM tool_calls WHERE episode_id=?', (eid,)).fetchall():
                    if idx < len(items):
                        x = items[idx]; pieces.update(leaked(content or '', x['result']['content'] or ''))
                        pieces.update(leaked(inp or '', json.dumps(x['input'], ensure_ascii=False)))
            e['category'] = o[3].get('category'); e['messages']['L1']['summary'] = o[2]
        put(con, out['session'], out['episodes']); rebuilt.add(sid)
    pieces = sorted(pieces, key=len, reverse=True)
    for eid, sid, req, rep, summ, body in con.execute('SELECT episode_id, session_id, request, final_reply, summary, body FROM episodes').fetchall():
        b = json.loads(body); new_summ = summ and scrub(mask(summ), pieces)
        if sid not in rebuilt: req, rep, b = mask(req or ''), mask(rep or ''), json.loads(mask_json(body))
        if b.get('messages', {}).get('L1'): b['messages']['L1']['summary'] = new_summ
        con.execute('UPDATE episodes SET request=?, final_reply=?, summary=?, body=? WHERE episode_id=?', (req, rep, new_summ, json.dumps(b, ensure_ascii=False), eid))
        con.execute('UPDATE episodes_fts SET request=?, final_reply=?, summary=? WHERE episode_id=?', (req, rep, new_summ or '', eid))
        if sid not in rebuilt:
            for rid, inp, content in con.execute('SELECT rowid, input, content FROM tool_calls WHERE episode_id=?', (eid,)).fetchall():
                con.execute('UPDATE tool_calls SET input=?, content=? WHERE rowid=?', (mask_json(inp), content and mask(content), rid))
            for rid, cmd, err in con.execute('SELECT rowid, command, error FROM modifications WHERE episode_id=?', (eid,)).fetchall():
                con.execute('UPDATE modifications SET command=?, error=? WHERE rowid=?', (cmd and mask(cmd), err and mask(err), rid))
    con.execute("INSERT OR REPLACE INTO meta VALUES ('mask_version', ?)", (str(MASK_VERSION),)); con.commit()
    return True

def _migrate_no_ast(con):
    """older stores: drop the AST table, the symbols column and rebuild the FTS index without it"""
    con.executescript('DROP TABLE IF EXISTS ast; DROP TABLE IF EXISTS episodes_fts; ALTER TABLE episodes DROP COLUMN symbols;')
    for line in SCHEMA.split(';'):
        if 'episodes_fts' in line: con.execute(line)
    con.execute('INSERT INTO episodes_fts SELECT episode_id, request, final_reply, coalesce(summary, \'\'), files, tools FROM episodes')
    for eid, body in con.execute('SELECT episode_id, body FROM episodes').fetchall():
        b = json.loads(body)
        if 'ast' in b: b.pop('ast'); con.execute('UPDATE episodes SET body=? WHERE episode_id=?', (json.dumps(b, ensure_ascii=False), eid))
    con.commit()

def _drop_episode(con, eid):
    for t in ('episodes', 'tool_calls', 'modifications'): con.execute(f'DELETE FROM {t} WHERE episode_id=?', (eid,))
    con.execute('DELETE FROM episodes_fts WHERE episode_id=?', (eid,))

def put(con, session, eps):
    """replace one session and its episodes."""
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    old = {r[0]: r[1:] for r in con.execute('SELECT episode_id, request, final_reply, summary, category FROM episodes WHERE session_id=? AND summary IS NOT NULL',
                                            (session['session_id'],))}
    for e in eps:                       # a summary made on use survives re-ingest while its episode is unchanged
        o = old.get(e['episode_id']); L1 = e['messages']['L1']
        if o and not L1.get('summary') and (o[0], o[1]) == (L1['request'], L1['final_reply']):
            L1['summary'] = o[2]
            if o[3] and not e.get('category'): e['category'] = {'code': o[3], 'label': EP.CATEGORIES.get(o[3]), 'source': 'llm'}
    for (eid,) in con.execute('SELECT episode_id FROM episodes WHERE session_id=?', (session['session_id'],)).fetchall(): _drop_episode(con, eid)
    con.execute('INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)',
                (session['session_id'], session['agent'], session.get('repo_id'), session.get('transcript_path'), session['time']['start'],
                 session['time']['end'], session['episodes'], json.dumps(session['compactions']), json.dumps(session['model_changes']), now))
    for e in eps:
        L1 = e['messages']['L1']; items = e['messages']['L3']['items']
        files = sorted({m['file'] for m in e['modifications'] if m.get('file')})
        tools = sorted({x['tool'] for x in items})
        body = dict(e); body['messages'] = {'L1': L1, 'L2': e['messages']['L2']}      # L3 lives in tool_calls
        cat = (e.get('category') or {}).get('code')
        con.execute('INSERT INTO episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (e['episode_id'], e['session_id'], int(e['episode_id'].rsplit('#', 1)[1]), e['project']['repo_id'], e['project']['path'],
                     e['source']['agent'], e['source']['model'], e['time']['start'], e['time']['end'], cat, L1['request'], L1['final_reply'],
                     L1.get('summary'), ' '.join(files), ' '.join(tools), json.dumps(body, ensure_ascii=False), now))
        con.executemany('INSERT INTO tool_calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                        [(e['episode_id'], i, x['seq'], x['ts'], x['tool'], int(x['is_mcp']), json.dumps(x['input'], ensure_ascii=False),
                          int(x['input_truncated']), json.dumps(x.get('input_truncated_fields', [])), int(x['result']['is_error']),
                          x['result']['content'], int(x['result']['truncated'])) for i, x in enumerate(items)])
        con.executemany('INSERT INTO modifications VALUES (?,?,?,?,?,?,?,?,?,?)',
                        [(e['episode_id'], i, m['seq'], m['ts'], m['kind'], m.get('file'), m.get('command'), m.get('attempt'), m['outcome'], m.get('error'))
                         for i, m in enumerate(e['modifications'])])
        con.execute('INSERT INTO episodes_fts VALUES (?,?,?,?,?,?)',
                    (e['episode_id'], L1['request'], L1['final_reply'], L1.get('summary') or '', ' '.join(files), ' '.join(tools)))

# ---------------------------------------------------------------- read side (used by api/server.py)
def l3(con, eid, offset=0, limit=None):
    total = con.execute('SELECT count(*) FROM tool_calls WHERE episode_id=?', (eid,)).fetchone()[0]
    rows = con.execute('SELECT seq, ts, tool, is_mcp, input, input_truncated, input_truncated_fields, is_error, content, content_truncated '
                       'FROM tool_calls WHERE episode_id=? AND idx>=? ORDER BY idx LIMIT ?', (eid, offset, -1 if limit is None else limit)).fetchall()
    items = []
    for seq, ts, tool, mcp, inp, it, itf, err, content, ct in rows:
        x = {'seq': seq, 'ts': ts, 'tool': tool, 'is_mcp': bool(mcp), 'input': json.loads(inp), 'input_truncated': bool(it),
             'result': {'is_error': bool(err), 'content': content, 'truncated': bool(ct)}}
        if it: x['input_truncated_fields'] = json.loads(itf)
        items.append(x)
    return {'total': total, 'offset': offset, 'items': items}

def decisions_for(dcon, e):
    """v0.6 decision store: decisions of the same session inside the episode's time range."""
    if dcon is None: return []
    rows = dcon.execute("""SELECT decision_id, decision, status, superseded_by, quote FROM decisions
                           WHERE session_id=? AND decided_at BETWEEN ? AND ? AND status<>'abandoned' ORDER BY decided_at""",
                        (e['session_id'], e['time']['start'], e['time']['end'])).fetchall()
    return [dict(zip(('id', 'text', 'status', 'superseded_by', 'quote'), r)) for r in rows]

def episode(con, eid, detail=('L1',), l3_offset=0, l3_limit=50, dcon=None):
    r = con.execute('SELECT body FROM episodes WHERE episode_id=?', (eid,)).fetchone()
    if not r: return None
    e = json.loads(r[0]); full = e.pop('messages'); m = {}
    if 'L1' in detail: m['L1'] = dict(full['L1'], decisions=decisions_for(dcon, e))
    if 'L2' in detail: m['L2'] = full['L2']
    if 'L3' in detail: m['L3'] = l3(con, eid, l3_offset, l3_limit)
    e['messages'] = m
    return e

def enc_cursor(n): return base64.urlsafe_b64encode(str(n).encode()).decode()
def dec_cursor(c):
    try: return int(base64.urlsafe_b64decode(c.encode()).decode()) if c else 0
    except Exception: raise ValueError('bad cursor')

# ---------------------------------------------------------------- ingest (used by pipeline.update)
def _hash(path):
    import hashlib
    with open(path, 'rb') as f: return hashlib.sha256(f.read()).hexdigest()

def ingest(con, files, scope_of=None, summaries=False, workers=6, log=print):
    """files: transcript paths. scope_of(path) -> project name stored as repo_id. Unchanged files are skipped."""
    have = dict(con.execute('SELECT transcript_path, raw_hash FROM ingest_state'))
    todo = [(f, h) for f in files for h in [_hash(f)] if have.get(f) != h]
    def work(fh):
        f, h = fh
        out = EP.build(f, scope_of(f) if scope_of else None, with_session=True)
        if summaries is True and out['episodes']: EP.add_l1(out['episodes'])
        return f, h, out
    n = 0
    with ThreadPoolExecutor(workers) as ex:
        for k, (f, h, out) in enumerate(ex.map(work, todo), 1):
            put(con, out['session'], out['episodes']); n += len(out['episodes'])
            con.execute('INSERT OR REPLACE INTO ingest_state VALUES (?,?,?,?)', (f, h, out['session']['session_id'], time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())))
            con.commit()
            if k % 20 == 0: log(f'  episodes: {k}/{len(todo)} transcripts, {n} episodes')
    return {'transcripts_changed': len(todo), 'transcripts_unchanged': len(files) - len(todo), 'episodes_written': n}

def unsummarized(con, eids):
    if not eids: return []
    q = ','.join('?' * len(eids))
    return [r[0] for r in con.execute(f'SELECT episode_id FROM episodes WHERE summary IS NULL AND episode_id IN ({q})', list(eids))]

def summarize(con, eids):
    """[episodes] summaries = "lazy": L1 summary + category for these episodes, made when they are first used and written
    back (episodes row, body, FTS). An episode changed by an update meanwhile (other request / reply) is left alone.
    -> number summarized"""
    rows = con.execute(f'SELECT body FROM episodes WHERE summary IS NULL AND episode_id IN ({",".join("?" * len(eids))})', list(eids)).fetchall() if eids else []
    eps = [json.loads(b) for (b,) in rows]
    if not eps: return 0
    EP.add_l1(eps)
    n = 0
    for e in eps:
        L1 = e['messages']['L1']; summ = L1.get('summary'); cat = (e.get('category') or {}).get('code')
        if not summ: continue
        cur = con.execute('UPDATE episodes SET summary=?, category=?, body=? WHERE episode_id=? AND summary IS NULL AND request=? AND final_reply=?',
                          (summ, cat, json.dumps(e, ensure_ascii=False), e['episode_id'], L1['request'], L1['final_reply']))
        if cur.rowcount:
            con.execute('UPDATE episodes_fts SET summary=? WHERE episode_id=?', (summ, e['episode_id'])); n += 1
    con.commit()
    return n

def stats(con):
    return {'sessions': con.execute('SELECT count(*) FROM sessions').fetchone()[0],
            'episodes': con.execute('SELECT count(*) FROM episodes').fetchone()[0],
            'summarized': con.execute('SELECT count(*) FROM episodes WHERE summary IS NOT NULL').fetchone()[0],
            'by_agent': dict(con.execute('SELECT agent, count(*) FROM episodes GROUP BY agent').fetchall())}
