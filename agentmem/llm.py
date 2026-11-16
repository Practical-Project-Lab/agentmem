"""LLM calls for every pipeline step (JSON in the reply is parsed and returned).

backends
  cli  `claude -p` (Claude Code subscription). ALWAYS run with tools off: transcripts contain instructions written for
       other agents, and a tool-enabled call can act on them (clone repos, start containers, read ~/.ssh). Flags:
       --tools "" --strict-mcp-config --no-session-persistence (the last one stops every call from saving a transcript).
  api  Anthropic Messages API (pip install anthropic). Key: $ANTHROPIC_API_KEY, else the macOS Keychain item
       "anthropic-api-key". A ledger (api_ledger.jsonl in the data dir) caps the total real spend across runs.

configure() is called once by the CLI / server from agentmem.toml; environment variables override it:
  AGENTMEM_BACKEND (cli|api), AGENTMEM_BUDGET_USD (per process), AGENTMEM_API_CAP_USD (all runs, api backend),
  AGENTMEM_LIMIT_WAIT_HOURS (how long to wait out a CLI usage limit).
"""
import datetime, json, os, re, signal, subprocess, threading, time

class LLMError(RuntimeError): pass
class BudgetExceeded(RuntimeError): pass

PRICE = {'claude-haiku-5-5': (0.10, 0.50), 'claude-sonnet-5-5': (2.0, 10.0), 'claude-opus-5-5': (4.0, 20.0)}  # $/MTok in, out
CFG = {'backend': 'cli', 'model': 'claude-haiku-5-5', 'judge_model': 'claude-sonnet-5-5', 'budget': 10.0, 'api_cap': 30.0,
       'data_dir': '.', 'limit_wait_hours': 5.5}
SPENT = [0.0]
_LOCK = threading.Lock()
_LIMIT_DEADLINE = [None]
_CLIENT = [None]

def configure(**kw):
    CFG.update({k: v for k, v in kw.items() if v is not None})
    env = {'backend': 'AGENTMEM_BACKEND', 'budget': 'AGENTMEM_BUDGET_USD', 'api_cap': 'AGENTMEM_API_CAP_USD',
           'limit_wait_hours': 'AGENTMEM_LIMIT_WAIT_HOURS'}
    for k, e in env.items():
        if os.environ.get(e): CFG[k] = os.environ[e] if k == 'backend' else float(os.environ[e])
    if CFG['backend'] not in ('cli', 'api'): raise ValueError('llm backend must be cli or api')
    os.makedirs(CFG['data_dir'], exist_ok=True)

def _log(rec):
    with _LOCK, open(os.path.join(CFG['data_dir'], 'llm_calls.jsonl'), 'a') as f: f.write(json.dumps(rec, ensure_ascii=False) + '\n')

def _run(cmd, prompt, timeout):
    """own process group; on timeout kill the whole group (CLI children can keep the pipes open and hang the call)."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         cwd=CFG['data_dir'], start_new_session=True)
    try:
        out, err = p.communicate(prompt, timeout=timeout)
        return subprocess.CompletedProcess(cmd, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        try: p.communicate(timeout=10)
        except Exception: pass
        return subprocess.CompletedProcess(cmd, -9, '', f'timeout after {timeout}s')

CLI_FLAGS = ['--output-format', 'json', '--tools', '', '--strict-mcp-config', '--no-session-persistence', '--permission-mode', 'default']

def _cli(prompt, model, timeout):
    r = _run(['claude', '-p', '--model', model, *CLI_FLAGS], prompt, timeout)
    try: out = json.loads(r.stdout)
    except json.JSONDecodeError: out = {'result': r.stdout[:300], 'is_error': True}
    cost = out.get('total_cost_usd') or 0
    failed = bool(out.get('is_error')) or r.returncode != 0 or cost == 0
    return out.get('result', '') or '', cost, out.get('duration_ms'), (((out.get('result') or '')[:200] + ' | ' + r.stderr[:200]) if failed else None)

def _api_key():
    if os.environ.get('ANTHROPIC_API_KEY'): return os.environ['ANTHROPIC_API_KEY']
    r = subprocess.run(['security', 'find-generic-password', '-a', os.environ.get('USER', ''), '-s', 'anthropic-api-key', '-w'],
                       capture_output=True, text=True) if os.path.exists('/usr/bin/security') else None
    if not r or r.returncode != 0: raise LLMError('API key not found: set ANTHROPIC_API_KEY (or the macOS Keychain item "anthropic-api-key")')
    return r.stdout.strip()

def _ledger(): return os.path.join(CFG['data_dir'], 'api_ledger.jsonl')
def api_spent():
    p = _ledger()
    return sum(json.loads(l)['cost'] for l in open(p) if l.strip()) if os.path.exists(p) else 0.0

def _api(prompt, model, timeout):
    import anthropic
    with _LOCK:
        if api_spent() >= CFG['api_cap']: raise BudgetExceeded(f'API total ${api_spent():.2f} >= cap ${CFG["api_cap"]:.2f} ({_ledger()})')
    if _CLIENT[0] is None: _CLIENT[0] = anthropic.Anthropic(api_key=_api_key(), max_retries=4)
    t0 = time.time()
    try:
        m = _CLIENT[0].with_options(timeout=timeout).messages.create(model=model, max_tokens=16000, messages=[{'role': 'user', 'content': prompt}])
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.NotFoundError, anthropic.BadRequestError) as e:
        raise LLMError(f'API {type(e).__name__}: {e}')
    except (anthropic.RateLimitError, anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        return '', 0.0, int(1000 * (time.time() - t0)), f'{type(e).__name__}: {str(e)[:200]}'
    u = m.usage; pi, po = PRICE.get(model, PRICE['claude-sonnet-5-5'])
    inp = (u.input_tokens or 0) + 1.25 * (getattr(u, 'cache_creation_input_tokens', 0) or 0) + 0.1 * (getattr(u, 'cache_read_input_tokens', 0) or 0)
    cost = (inp * pi + (u.output_tokens or 0) * po) / 1e6
    with _LOCK, open(_ledger(), 'a') as f: f.write(json.dumps({'t': now(), 'model': model, 'cost': cost}) + '\n')
    txt = ''.join(b.text for b in m.content if b.type == 'text')
    err = None if m.stop_reason in ('end_turn', 'stop_sequence') else f'stop_reason={m.stop_reason}'
    return txt, cost, int(1000 * (time.time() - t0)), err

def llm(prompt, step, timeout=600, retries=4, model=None):
    """-> (parsed JSON object, cost). Raises LLMError after retries (a failed call never looks like an empty result,
    so watermarks never move past unprocessed messages) and BudgetExceeded once the process budget is used up."""
    model = model or CFG['model']; last = ''; attempt = -1
    while attempt + 1 < retries:
        attempt += 1
        if SPENT[0] >= CFG['budget']: raise BudgetExceeded(f'spent ${SPENT[0]:.2f} >= budget ${CFG["budget"]:.2f} at {step}')
        txt, cost, ms, err = (_api if CFG['backend'] == 'api' else _cli)(prompt, model, timeout)
        with _LOCK: SPENT[0] += cost or 0
        _log({'t': now(), 'step': step, 'model': model, 'cost': cost, 'ms': ms, 'len': len(prompt), 'attempt': attempt, 'error': err})
        if err and re.search(r'hit your .*limit', err):          # CLI usage limit: wait for the reset instead of burning retries
            if _LIMIT_DEADLINE[0] is None: _LIMIT_DEADLINE[0] = time.time() + CFG['limit_wait_hours'] * 3600
            if time.time() < _LIMIT_DEADLINE[0]:
                print(f'[llm] usage limit, waiting 15 min: {err[:80]}', flush=True); time.sleep(900); attempt -= 1; continue
        if err: last = err; time.sleep(20 * (attempt + 1)); continue
        m = re.search(r'\{[\s\S]*\}', txt)
        try: return (json.loads(m.group(0)) if m else {}), cost
        except json.JSONDecodeError: last = 'unparseable JSON: ' + txt[:200]
    raise LLMError(f'{step}: {last}')

def norm(s): return re.sub(r'\s+', ' ', s or '').strip()
def parse(t): return datetime.datetime.fromisoformat(t.replace('Z', '+00:00'))
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
