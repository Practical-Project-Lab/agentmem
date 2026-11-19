"""Decisions against the project's documents (stage `docs`).

Documents are read from the repository at `rev` (committed content, not the working tree), split into sections at
Markdown headings, and indexed (BM25). For each active decision the closest sections are judged by the LLM:
agrees (the document says the same) | contradicts (the document says otherwise) | unrelated. Only agrees / contradicts
are kept; a pair is judged once per section text (a changed section is judged again).

documents : [[projects]] docs = ["docs/**/*.md", "SPEC.md"] (fnmatch on repository paths); default every *.md / *.mdx
            outside vendored folders. Repository: the same as stage `commits` (code.repo_of).
candidates: up to 3 sections per decision, BM25 over the decision sentence + reason, and at least 2 shared words
LLM calls : one per 8 decisions; decisions with no candidate section cost nothing

tables (decisions.db): documents, doc_sections, doc_fts, decision_docs, decision_docs_none (pairs judged unrelated)
"""
import fnmatch, hashlib, json, re, time
from concurrent.futures import ThreadPoolExecutor
from . import code as CODE
from .llm import llm

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (path TEXT PRIMARY KEY, blob TEXT, rev TEXT, indexed_at TEXT);
CREATE TABLE IF NOT EXISTS doc_sections (id TEXT PRIMARY KEY, path TEXT, n INTEGER, heading TEXT, text TEXT, hash TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(id UNINDEXED, heading, text, tokenize='trigram');
CREATE TABLE IF NOT EXISTS decision_docs (decision_id TEXT, section_id TEXT, section_hash TEXT, relation TEXT, note TEXT,
  judged_at TEXT, PRIMARY KEY (decision_id, section_id));
CREATE TABLE IF NOT EXISTS decision_docs_none (decision_id TEXT, section_id TEXT, section_hash TEXT, PRIMARY KEY (decision_id, section_id));
"""
DEFAULT_GLOBS = ['*.md', '*.mdx', '**/*.md', '**/*.mdx']
SKIP_DIRS = ('node_modules/', 'vendor/', 'third_party/', '.venv/', 'site-packages/', 'dist/', 'build/')
MAX_SECTION, K, BATCH, MIN_SHARED = 4000, 3, 8, 2
STOP = set('the and for with that this from into are was were has have not use uses using 한다 한다. 하기로 한다 있다 없다 으로 에서 하고 그리고'.split())

def ensure(con): con.executescript(SCHEMA)

def globs_of(cfg):
    pr = next((p for p in cfg['projects'] if p['name'] == getattr(cfg, 'project', None)), None) or (cfg['projects'][0] if len(cfg['projects']) == 1 else {})
    return pr.get('docs') or DEFAULT_GLOBS

def sections(text):
    """[(heading path, body)] split at Markdown headings; text before the first heading is its own section"""
    out, stack, cur, buf = [], [], '', []
    fence = False
    for line in text.splitlines():
        if line.lstrip().startswith('```'): fence = not fence
        m = None if fence else re.match(r'^(#{1,6})\s+(.*?)\s*#*\s*$', line)
        if m:
            if ''.join(buf).strip(): out.append((cur, '\n'.join(buf).strip()))
            lvl = len(m.group(1)); stack = [h for h in stack if h[0] < lvl] + [(lvl, m.group(2))]
            cur = ' > '.join(h[1] for h in stack); buf = []
        else: buf.append(line)
    if ''.join(buf).strip(): out.append((cur, '\n'.join(buf).strip()))
    return [(h, b[:MAX_SECTION]) for h, b in out]

def sync_documents(con, repo, rev, globs):
    """index documents at rev; only changed blobs are re-split"""
    listing = CODE.git(repo, 'ls-tree', '-r', rev, check=False) or ''
    blobs = {}
    for line in listing.splitlines():
        meta, _, path = line.partition('\t')
        parts = meta.split()
        if len(parts) == 3 and parts[1] == 'blob' and any(fnmatch.fnmatch(path, g) for g in globs) and not any(s in path for s in SKIP_DIRS):
            blobs[path] = parts[2]
    have = dict(con.execute('SELECT path, blob FROM documents'))
    stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()); st = {'documents': len(blobs), 'changed': 0, 'removed': 0}
    for path in set(have) - set(blobs):
        _drop(con, path); con.execute('DELETE FROM documents WHERE path=?', (path,)); st['removed'] += 1
    for path, blob in blobs.items():
        if have.get(path) == blob: continue
        text = CODE.git(repo, 'cat-file', 'blob', blob, check=False) or ''
        _drop(con, path)
        for n, (h, body) in enumerate(sections(text)):
            sid = f'{path}#{n}'
            con.execute('INSERT INTO doc_sections VALUES (?,?,?,?,?,?)', (sid, path, n, h, body, hashlib.sha1((h + '\n' + body).encode()).hexdigest()[:16]))
            con.execute('INSERT INTO doc_fts VALUES (?,?,?)', (sid, h, body))
        con.execute('INSERT OR REPLACE INTO documents VALUES (?,?,?,?)', (path, blob, rev, stamp)); st['changed'] += 1
    con.execute('DELETE FROM decision_docs WHERE section_id NOT IN (SELECT id FROM doc_sections)')
    con.execute('DELETE FROM decision_docs_none WHERE section_id NOT IN (SELECT id FROM doc_sections)')
    con.commit()
    st['sections'] = con.execute('SELECT count(*) FROM doc_sections').fetchone()[0]
    return st

def _drop(con, path):
    con.execute('DELETE FROM doc_fts WHERE id IN (SELECT id FROM doc_sections WHERE path=?)', (path,))
    con.execute('DELETE FROM doc_sections WHERE path=?', (path,))

# ---------------------------------------------------------------- candidates
JOSA = re.compile(r'(으로|에서|에게|까지|부터|처럼|보다|이나|으로는|에는|로는|는|은|을|를|이|가|로|에|의|와|과|도|만)$')

def terms(text):
    """lower-cased words of 2+ characters (Korean particles stripped), without stop words"""
    out = set()
    for t in re.findall(r'[\w./:\-]+', (text or '').lower()):
        t = t.strip('./:-')
        if re.search(r'[가-힣]$', t): t = JOSA.sub('', t)
        if len(t) >= 2 and t not in STOP and not t.isdigit(): out.add(t)
    return out

def candidates(con, text):
    ts = sorted(terms(text), key=len, reverse=True)[:24]
    fts = [t for t in ts if len(t) >= 3]                      # trigram index: shorter words cannot be searched
    if not fts: return []
    q = ' OR '.join('"' + t.replace('"', '') + '"' for t in fts)
    try: rows = con.execute('SELECT f.id, s.heading, s.text, s.hash FROM doc_fts f JOIN doc_sections s ON s.id=f.id WHERE doc_fts MATCH ? ORDER BY bm25(doc_fts) LIMIT 12', (q,)).fetchall()
    except Exception: return []
    want = set(ts); out = []
    for sid, h, body, hh in rows:
        low = (h + ' ' + body).lower()
        if sum(1 for t in want if t in low) >= MIN_SHARED: out.append((sid, h, body, hh))
        if len(out) == K: break
    return out

PROMPT = """각 결정이 프로젝트 문서의 해당 절과 어떤 관계인지 판정하라. JSON만 출력.
- agrees: 문서가 같은 것을 정해 두었거나 설명한다
- contradicts: 문서가 다른 방식·값·도구를 정해 두었다 (결정이 문서를 바꿨는데 문서가 갱신되지 않은 경우 포함)
- unrelated: 주제가 다르거나 판단할 수 없다
note: contradicts / agrees일 때 근거를 한국어 한 문장으로. 문서와 결정에 없는 내용 금지.
출력: {{"items":[{{"decision":"D-..","section":"..","relation":"agrees|contradicts|unrelated","note":".."}}]}}

{items}
"""

def judge(batch):
    """batch: [(did, decision text, [(sid, heading, body, hash)])] -> {(did, sid): (relation, note)}"""
    blocks = []
    for did, text, secs in batch:
        blocks.append(f'## 결정 {did}\n{text}\n' + '\n'.join(f'### 절 {sid} ({h or "(머리말)"})\n{body[:1500]}' for sid, h, body, _ in secs))
    out, _ = llm(PROMPT.format(items='\n\n'.join(blocks)), 'docs_judge')
    if not isinstance(out, dict) or not isinstance(out.get('items'), list):   # never read a reply without items as "unrelated"
        raise ValueError(f'docs_judge: reply without items: {str(out)[:200]}')
    res = {}
    for it in out['items']:
        if isinstance(it, dict) and it.get('relation') in ('agrees', 'contradicts', 'unrelated'):
            res[(it.get('decision'), it.get('section'))] = (it['relation'], (it.get('note') or '')[:400])
    return res

def run(con, cfg, workers=4, log=print):
    ensure(con)
    repo = CODE.repo_of(cfg)
    if not repo: return {'skipped': 'no git repository for this project ([[projects]] repo = "...")'}
    rev = CODE.rev_of(cfg)
    st = sync_documents(con, repo, rev, globs_of(cfg))
    if not st['sections']: return dict(st, judged=0)
    judged = {(d, s): h for d, s, h in con.execute('SELECT decision_id, section_id, section_hash FROM decision_docs')}
    judged.update({(d, s): h for d, s, h in con.execute('SELECT decision_id, section_id, section_hash FROM decision_docs_none')})
    todo = []
    for did, d, r in con.execute("""SELECT decision_id, decision, coalesce(reason,'') FROM decisions WHERE status='active'
                                    AND decision_id NOT IN (SELECT decision_id FROM dup_of)"""):
        secs = [s for s in candidates(con, d + ' ' + r) if judged.get((did, s[0])) != s[3]]
        if secs: todo.append((did, d, secs))
    st.update(candidates=len(todo), judged=0, agrees=0, contradicts=0, failed=0, unanswered=0)
    stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    def safe(b):
        try: return b, judge(b)
        except Exception as e: log(f'  docs: judge failed: {str(e)[:120]}'); return b, None
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    for i in range(0, len(batches), 25):                        # commit as we go; a stop keeps finished work
        with ThreadPoolExecutor(workers) as ex: part = list(ex.map(safe, batches[i:i + 25]))
        for b, res in part:
            if res is None: st['failed'] += len(b); continue
            for did, _, secs in b:
                for sid, _, _, hh in secs:
                    if (did, sid) not in res: st['unanswered'] += 1; continue      # not judged: asked again next run
                    rel, note = res[(did, sid)]
                    if rel == 'unrelated':
                        con.execute('INSERT OR REPLACE INTO decision_docs_none VALUES (?,?,?)', (did, sid, hh))
                        con.execute('DELETE FROM decision_docs WHERE decision_id=? AND section_id=?', (did, sid))
                    else:
                        con.execute('DELETE FROM decision_docs_none WHERE decision_id=? AND section_id=?', (did, sid))
                        con.execute('INSERT OR REPLACE INTO decision_docs VALUES (?,?,?,?,?,?)', (did, sid, hh, rel, note, stamp)); st[rel] += 1
                st['judged'] += 1
        con.commit()
    return st

# ---------------------------------------------------------------- read side
def docs_of(con, did):
    """[{path, heading, relation, note}] (contradicts first)"""
    try:
        rows = con.execute("""SELECT s.path, s.heading, d.relation, d.note FROM decision_docs d JOIN doc_sections s ON s.id=d.section_id
                              AND s.hash=d.section_hash          -- a judgment of an older text of the section is not shown
                              WHERE d.decision_id=? ORDER BY d.relation='agrees', s.path, s.n""", (did,)).fetchall()
    except Exception: return []
    return [{'path': p, 'heading': h, 'relation': r, 'note': n} for p, h, r, n in rows]
