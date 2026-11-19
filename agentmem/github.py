"""Decisions linked to GitHub issues and pull requests (stage `github`, no LLM).

repository : [[projects]] github = "owner/name", else the `origin` remote of the project's git checkout when it is on
             github.com. Read with the `gh` CLI (uses its login; private repositories work). Issues and PRs are fetched
             incrementally (updated since the last run) and kept in decisions.db; nothing is sent anywhere.
links      : pr        the commit the decision's edit landed in (stage `commits`) belongs to this PR
             closes    that PR closes this issue ("fixes / closes / resolves #N" in its title or body)
             mentioned the decision's sentence / quote / surrounding messages name the issue or PR
                       (a github.com/owner/name/(issues|pull)/N URL, or #N when N is a known issue / PR number)

tables (decisions.db): gh_items, commit_prs, decision_links, gh_state
"""
import json, re, subprocess, time
from . import code as CODE

SCHEMA = """
CREATE TABLE IF NOT EXISTS gh_items (number INTEGER PRIMARY KEY, kind TEXT, title TEXT, state TEXT, url TEXT, author TEXT,
  created_at TEXT, updated_at TEXT, closed_at TEXT, merged_at TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS commit_prs (sha TEXT, number INTEGER, PRIMARY KEY (sha, number));
CREATE TABLE IF NOT EXISTS commit_prs_checked (sha TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS decision_links (decision_id TEXT, number INTEGER, via TEXT, PRIMARY KEY (decision_id, number, via));
CREATE TABLE IF NOT EXISTS gh_state (key TEXT PRIMARY KEY, value TEXT);
"""
CLOSES = re.compile(r'(?i)\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s*:?\s*#(\d+)')

def ensure(con): con.executescript(SCHEMA)

def gh(*args):
    """JSON from `gh api`; raises RuntimeError with gh's message"""
    r = subprocess.run(['gh', 'api', *args], capture_output=True, text=True, errors='replace')
    if r.returncode: raise RuntimeError(f'gh api {args[0]}: {(r.stderr or r.stdout).strip()[:200]}')
    out = r.stdout.strip()
    if not out: return []
    if '--paginate' in args:                                   # pages concatenated: ][ between arrays
        return [x for page in json.loads('[' + re.sub(r'\]\s*\[', '],[', out) + ']') for x in page]
    return json.loads(out)

def slug_of(cfg):
    pr = next((p for p in cfg['projects'] if p['name'] == getattr(cfg, 'project', None)), None) or (cfg['projects'][0] if len(cfg['projects']) == 1 else {})
    if pr.get('github'): return pr['github']
    repo = CODE.repo_of(cfg)
    url = (CODE.git(repo, 'remote', 'get-url', 'origin', check=False) or '').strip() if repo else ''
    m = re.search(r'github\.com[:/]([\w.\-]+/[\w.\-]+?)(?:\.git)?/?$', url)
    return m.group(1) if m else None

def sync_items(con, slug, api=gh):
    """issues + PRs updated since the last run (the issues endpoint lists both; PRs get merged_at from the pulls list)"""
    since = (con.execute("SELECT value FROM gh_state WHERE key='since'").fetchone() or [None])[0]
    q = f'repos/{slug}/issues?state=all&per_page=100&sort=updated&direction=asc' + (f'&since={since}' if since else '')
    items = api(q, '--paginate')
    started = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    prs = [i['number'] for i in items if i.get('pull_request')]
    for i in items:
        merged = (i.get('pull_request') or {}).get('merged_at')
        con.execute('INSERT OR REPLACE INTO gh_items VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (i['number'], 'pr' if i.get('pull_request') else 'issue', i.get('title'), 'merged' if merged else i.get('state'),
                     i.get('html_url'), (i.get('user') or {}).get('login'), i.get('created_at'), i.get('updated_at'), i.get('closed_at'),
                     merged, (i.get('body') or '')[:20000]))
    con.execute("INSERT OR REPLACE INTO gh_state VALUES ('since', ?)", (started,)); con.execute("INSERT OR REPLACE INTO gh_state VALUES ('repo', ?)", (slug,))
    con.commit()
    return {'fetched': len(items), 'prs': len(prs)}

RECHECK_DAYS = 30

def sync_commit_prs(con, slug, api=gh, now=None):
    """which PR each landed commit belongs to (one call per landed commit). A commit with no PR yet is asked again on
    later runs (the PR is often opened after the commit) until it is RECHECK_DAYS old; one with a PR is settled."""
    from datetime import datetime, timezone, timedelta
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=RECHECK_DAYS)
    shas = [s for (s,) in con.execute('SELECT DISTINCT landed_sha FROM decision_code WHERE landed_sha IS NOT NULL AND landed_sha NOT IN (SELECT sha FROM commit_prs_checked)')]
    n = 0
    for sha in shas:
        try: pulls = api(f'repos/{slug}/commits/{sha}/pulls')
        except RuntimeError: continue                         # not pushed yet: ask again next run
        for p in pulls:
            con.execute('INSERT OR IGNORE INTO commit_prs VALUES (?,?)', (sha, p['number'])); n += 1
            if not con.execute('SELECT 1 FROM gh_items WHERE number=?', (p['number'],)).fetchone():
                con.execute('INSERT OR REPLACE INTO gh_items VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                            (p['number'], 'pr', p.get('title'), 'merged' if p.get('merged_at') else p.get('state'), p.get('html_url'),
                             (p.get('user') or {}).get('login'), p.get('created_at'), p.get('updated_at'), p.get('closed_at'), p.get('merged_at'), (p.get('body') or '')[:20000]))
        ts = (con.execute('SELECT ts FROM commits WHERE sha=?', (sha,)).fetchone() or [None])[0]
        try: old = ts is not None and datetime.fromisoformat(ts.replace('Z', '+00:00')) < cutoff
        except ValueError: old = True
        if pulls or old: con.execute('INSERT OR IGNORE INTO commit_prs_checked VALUES (?)', (sha,))
    con.commit()
    return {'commits_checked': len(shas), 'commit_pr_links': n}

def mentions(text, slug, known):
    out = {int(n) for n in re.findall(rf'github\.com/{re.escape(slug)}/(?:issues|pull)/(\d+)', text or '', re.I)}
    out |= {int(n) for n in re.findall(r'(?:^|[\s(\[,])#(\d{1,6})\b', text or '') if int(n) in known}
    return out

def build_links(con, slug):
    """rebuilt every run (cheap)"""
    con.execute('DELETE FROM decision_links')
    known = {n for (n,) in con.execute('SELECT number FROM gh_items')}
    closes = {}
    for n, title, body in con.execute("SELECT number, title, body FROM gh_items WHERE kind='pr'"):
        closes[n] = {int(x) for x in CLOSES.findall(f'{title or ""}\n{body or ""}') if int(x) in known}
    ins = set()
    for did, sha in con.execute('SELECT DISTINCT decision_id, landed_sha FROM decision_code WHERE landed_sha IS NOT NULL'):
        for (n,) in con.execute('SELECT number FROM commit_prs WHERE sha=?', (sha,)):
            ins.add((did, n, 'pr')); ins |= {(did, i, 'closes') for i in closes.get(n, ())}
    for did, d, q, sid, seq in con.execute("SELECT decision_id, decision, coalesce(quote,''), session_id, msg_seq FROM decisions WHERE status='active'"):
        text = d + '\n' + q
        if seq is not None:
            text += '\n' + '\n'.join(c for (c,) in con.execute('SELECT content FROM messages WHERE session_id=? AND seq BETWEEN ? AND ?', (sid, seq - 4, seq + 2)))
        ins |= {(did, n, 'mentioned') for n in mentions(text, slug, known)}
    con.executemany('INSERT OR IGNORE INTO decision_links VALUES (?,?,?)', sorted(ins))
    con.commit()
    by = {}
    for _, _, v in ins: by[v] = by.get(v, 0) + 1
    return {'links': len(ins), 'by_via': by}

def run(con, cfg, log=print, api=gh):
    ensure(con); CODE.ensure(con)
    slug = slug_of(cfg)
    if not slug: return {'skipped': 'no GitHub repository ([[projects]] github = "owner/name", or an origin remote on github.com)'}
    try:
        st = {'repo': slug, **sync_items(con, slug, api)}
        st.update(sync_commit_prs(con, slug, api))
    except (RuntimeError, FileNotFoundError) as e:
        log(f'  github: {e}'); st = {'repo': slug, 'fetch_error': str(e)[:200]}     # links from what is already stored
    st.update(build_links(con, slug))
    return st

# ---------------------------------------------------------------- read side
def links_of(con, did):
    """[{kind, number, title, state, url, via}]"""
    try:
        rows = con.execute("""SELECT g.kind, g.number, g.title, g.state, g.url, group_concat(l.via) FROM decision_links l
                              JOIN gh_items g USING(number) WHERE l.decision_id=? GROUP BY g.number ORDER BY g.kind='issue', g.number""", (did,)).fetchall()
    except Exception: return []
    return [{'kind': k, 'number': n, 'title': t, 'state': s, 'url': u, 'via': sorted(set(v.split(',')))} for k, n, t, s, u, v in rows]
