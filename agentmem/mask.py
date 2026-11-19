"""masking secrets in stored text, shared by the episode and decision stores

mask(text)      regex rules: known token shapes, `name = value` / `"name": "value"` assignments, command-line flags
                (--password X), mysql -pX, Bearer tokens, credentials in URLs
mask_deep(x)    every string inside dicts / lists, and the whole value of a field whose name is a secret name
                ({"password": "..."}, {"GITHUB_TOKEN": "..."})
mask_json(s)    a JSON text column (parsed, mask_deep, dumped)
MASK_VERSION    bump it whenever the rules change: stores built with an older version are re-masked in place on the next
                update (episode_store.remask, decisions.store.remask). Masking twice gives the same text.
"""
import json, re

MASK_VERSION = 2

# field / variable names whose value is a secret (DB_PASSWORD, github_token, client-secret, api_key, ...)
KEY = r'[\w-]*(?:api[_-]?key|apikey|secrets?|token|password|passwd|pwd|passphrase|private[_-]?key|credentials?)'
SECRET_KEY = re.compile('(?i)' + KEY)
KEEP = r'(?!\[MASKED)'                 # already masked: leave it

SECRET = [(re.compile(r'sk-[A-Za-z0-9_\-]{20,}'), '[MASKED_API_KEY]'),
          (re.compile(r'gh[pousr]_[A-Za-z0-9]{30,}'), '[MASKED_GH_TOKEN]'), (re.compile(r'hf_[A-Za-z0-9]{30,}'), '[MASKED_HF_TOKEN]'),
          (re.compile(r'AKIA[0-9A-Z]{16}'), '[MASKED_AWS_KEY]'),
          (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----'), '[MASKED_PRIVATE_KEY]'),
          # "password": "x"  /  token='x'   (JSON / dict / code text; the quotes stay)
          (re.compile(r'(?i)\b(' + KEY + r')\b(["\']?\s*[:=]\s*)"' + KEEP + r'(?:[^"\\\n]|\\.)*"'), r'\1\2"[MASKED]"'),
          (re.compile(r'(?i)\b(' + KEY + r')\b(["\']?\s*[:=]\s*)\'' + KEEP + r"(?:[^'\\\n]|\\.)*'"), r"\1\2'[MASKED]'"),
          # password=x  /  TOKEN: x
          (re.compile(r'(?i)\b(' + KEY + r')\b(\s*[:=]\s*)' + KEEP + r'(?!["\'])\S+'), r'\1\2[MASKED]'),
          # --password x  /  --api-key "x"
          (re.compile(r'(?i)(?<![\w-])(--?' + KEY + r')\b(\s+)(?!-)' + KEEP + r'("[^"\n]*"|\'[^\'\n]*\'|\S+)'), r'\1\2[MASKED]'),
          # mysql -pSECRET
          (re.compile(r'(?i)\b(mysql|mariadb|mysqldump|mysqladmin)\b([^\n|;&]*?\s-p)(?=\S)' + KEEP + r'\S+'), r'\1\2[MASKED]'),
          # Authorization: Bearer x
          (re.compile(r'(?i)\b(bearer|basic)(\s+)' + KEEP + r'[A-Za-z0-9._~+/=-]{8,}'), r'\1\2[MASKED]'),
          # scheme://user:password@host
          (re.compile(r'(?i)(\b[a-z][a-z0-9+.-]*://[^\s:/@]+:)' + KEEP + r'[^\s@/]+@'), r'\1[MASKED]@')]

def mask(t):
    for p, r in SECRET: t = p.sub(r, t)
    return t

def _secret_field(k, v):
    return (isinstance(k, str) and isinstance(v, (str, int, float)) and not isinstance(v, bool) and v != ''
            and SECRET_KEY.fullmatch(k) is not None)

def mask_deep(x):
    """every string inside dicts / lists; a field named like a secret loses its whole (string / number) value"""
    if isinstance(x, str): return mask(x)
    if isinstance(x, dict): return {k: ('[MASKED]' if _secret_field(k, v) else mask_deep(v)) for k, v in x.items()}
    if isinstance(x, list): return [mask_deep(v) for v in x]
    return x

def mask_json(s):
    """a JSON text column: parse, mask_deep, dump (plain mask() when it is not JSON)"""
    if s is None: return s
    try: v = json.loads(s)
    except (ValueError, TypeError): return mask(s)
    return json.dumps(mask_deep(v), ensure_ascii=False)
