"""Transcript discovery and normalization for the decision store (the episode store uses episodes.build directly).

formats (auto-detected, same detection as episodes.py)
  claude-code : ~/.claude/projects/<dir>/<session>.jsonl   records type=user|assistant, message.content = str | blocks
  omp         : ~/.omp/agent/sessions/**.jsonl            records type=message, message.role = user|assistant
  pi          : ~/.pi/agent/sessions/--<cwd>--/*.jsonl    same records as omp; only the active branch of the id/parentId tree
  codex       : ~/.codex/sessions/**/rollout-*.jsonl     what the user typed + assistant replies (episodes.codex_requests);
                                                          Codex's own subagent sessions (guardian review, ...) are skipped
normalized message = (role, ts, text): only human-readable text (tool calls / results are left to the episode store),
<system-reminder> blocks removed, secrets masked, harness / meta / sidechain / compaction-summary records skipped.
"""
import collections, fnmatch, glob, json, os, re
from . import episodes as EP

MAX_MSG = 20_000
SECRET = [(re.compile(r'sk-[A-Za-z0-9_\-]{20,}'), '[MASKED_API_KEY]'),
          (re.compile(r'(?i)\b(api[_-]?key|secret|token|password|passwd|pwd)\b(\s*[:=]\s*)\S+'), r'\1\2[MASKED]'),
          (re.compile(r'gh[pousr]_[A-Za-z0-9]{30,}'), '[MASKED_GH_TOKEN]'), (re.compile(r'hf_[A-Za-z0-9]{30,}'), '[MASKED_HF_TOKEN]'),
          (re.compile(r'AKIA[0-9A-Z]{16}'), '[MASKED_AWS_KEY]'),
          (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----'), '[MASKED_PRIVATE_KEY]')]
SYSR = re.compile(r'<system-reminder>[\s\S]*?</system-reminder>')
EXCLUDE = ('*/subagents/*',)          # Claude Code keeps subagent transcripts next to the session; they are not sessions

def find(cfg):
    out = []
    for s in cfg['sources']:
        for f in sorted(glob.glob(os.path.join(s['path'], s['glob']), recursive=True)):
            if any(fnmatch.fnmatch(f, x) for x in tuple(s.get('exclude', [])) + EXCLUDE): continue
            if os.path.isfile(f): out.append(os.path.abspath(f))
    return list(dict.fromkeys(out))

def mask(t):
    for p, r in SECRET: t = p.sub(r, t)
    return t

def _clean(t):
    t = SYSR.sub('', t or '').strip()
    if len(t) > MAX_MSG: t = t[:2000] + f'\n[...oversize {len(t)} chars not indexed]'
    return mask(t)

def read(path):
    """-> {session_id, format, cwd, title, messages: [(role, ts, text)]}; session_id matches episodes.build."""
    lines = []
    for l in open(path, encoding='utf-8', errors='replace'):
        if not l.strip(): continue
        try: lines.append(json.loads(l))
        except Exception: continue
    fmt = EP.detect_format(path); cwd = collections.Counter(); msgs = []; title = None
    if fmt == 'pi': lines = EP.active_branch(lines)
    if fmt == 'codex':
        P = lambda d: d.get('payload') if isinstance(d.get('payload'), dict) else {}
        meta = next((P(d) for d in lines if d.get('type') == 'session_meta'), {})
        sid = meta.get('id') or os.path.splitext(os.path.basename(path))[0][-36:]
        for d in lines:
            if d.get('type') in ('session_meta', 'turn_context') and P(d).get('cwd'): cwd[P(d)['cwd']] += 1
        if EP.codex_subagent(lines): return {'session_id': sid, 'format': fmt, 'cwd': None, 'title': None, 'messages': []}
        req = {seq: (ts, t) for seq, ts, t in EP.codex_requests(lines)}
        replies = any(d.get('type') == 'response_item' and P(d).get('type') == 'message' and P(d).get('role') == 'assistant' for d in lines)
        for seq, d in enumerate(lines):
            p = P(d)
            if seq in req:
                ts, t = req[seq]
                if not t or t.startswith(EP.CODEX_INJECTED + EP.SYNTHETIC_PREFIXES): continue
                role = 'user'
            elif d.get('type') == 'response_item' and p.get('type') == 'message' and p.get('role') == 'assistant':
                ts, t, role = d.get('timestamp'), EP._codex_text(p.get('content')), 'assistant'
            elif not replies and d.get('type') == 'event_msg' and p.get('type') == 'agent_message':
                ts, t, role = d.get('timestamp'), EP.MEM_CITE.sub('\n', p.get('message') or '').strip(), 'assistant'
            else: continue
            t = _clean(t)
            if t: msgs.append((role, ts, t))
        return {'session_id': sid, 'format': fmt, 'cwd': cwd.most_common(1)[0][0] if cwd else None, 'title': None, 'messages': msgs}
    if fmt in ('omp', 'pi'):
        sid = os.path.splitext(os.path.basename(path))[0].split('_', 1)[-1]
        for d in lines:
            if d.get('cwd'): cwd[d['cwd']] += 1
            if d.get('type') == 'session':
                sid = d.get('id', sid); title = d.get('title') or title; continue
            m = d.get('message')
            if d.get('type') != 'message' or not isinstance(m, dict) or m.get('role') not in ('user', 'assistant'): continue
            t = EP._text_blocks(m.get('content')).strip()
            if m['role'] == 'user' and t.startswith(EP.SYNTHETIC_PREFIXES): continue
            t = _clean(t)
            if t: msgs.append((m['role'], d.get('timestamp'), t))
    else:
        sid = next((d.get('sessionId') for d in lines if d.get('sessionId')), os.path.splitext(os.path.basename(path))[0])
        for d in lines:
            if d.get('cwd'): cwd[d['cwd']] += 1
            if d.get('type') == 'ai-title': title = d.get('aiTitle') or title
            if d.get('type') == 'summary' and not title: title = d.get('summary')
            if d.get('type') not in ('user', 'assistant') or d.get('isMeta') or d.get('isSidechain') or d.get('isCompactSummary'): continue
            t = EP._text_blocks((d.get('message') or {}).get('content')).strip()
            if d['type'] == 'user' and t.startswith(EP.SYNTHETIC_PREFIXES): continue
            t = _clean(t)
            if t: msgs.append((d['type'], d.get('timestamp'), t))
    return {'session_id': sid, 'format': fmt, 'cwd': cwd.most_common(1)[0][0] if cwd else None, 'title': title, 'messages': msgs}

def match_project(cfg, cwd):
    """first [[projects]] entry whose match is a prefix of cwd (absolute) or a substring of it (anything else)"""
    if not cwd: return None
    for pr in cfg['projects']:
        for m in pr['match']:
            if (m.startswith('/') and (cwd == m.rstrip('/') or cwd.startswith(m.rstrip('/') + '/'))) or (not m.startswith('/') and m in cwd):
                return pr['name']
    return None

def fallback_scope(cfg, cwd):
    if cfg['scope']['fallback'] == 'cwd' and cwd: return os.path.basename(cwd.rstrip('/')) or 'unknown'
    return 'unknown'
